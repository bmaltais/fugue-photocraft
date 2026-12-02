"""A client for PhotoCraft's control channel: newline-delimited JSON over a loopback TCP socket.

Every connection authenticates by challenge: the token is never sent, and the client checks the server's proof
before it answers with its own, so whatever else holds the port learns nothing. The protocol is described in
PhotoCraft's docs (control-protocol.md); the connection handling follows OpenFill (Apache-2.0, see NOTICE).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import socket
import time
from pathlib import Path
from typing import Any

# PhotoCraft's major.minor series this companion was written and tested against, with the version tried.
# A new series is added here once its calls have been checked, not before.
SUPPORTED_VERSIONS: dict[str, str] = {"0.23": "0.23.1", "0.24": "0.24.0-rc.2"}

# PhotoCraft 0.24 closes a control connection that has been quiet for 30 s (measured on 0.24.0-rc.2), and a job
# leaves it quiet while Fugue works. A call after this long a silence opens a fresh connection first, as
# PhotoCraft's own bridge does. Nothing is resent: the reconnect happens before the call is written.
IDLE_RECONNECT = 20.0


class ControlError(Exception):
    """PhotoCraft refused a call, or could not be reached. The message is for the person."""


class NotReachable(ControlError):
    """Nothing accepted the connection: PhotoCraft is gone, or is not where it was."""


class UnsupportedVersion(ControlError):
    def __init__(self, message: str, version: str = "") -> None:
        super().__init__(message)
        self.version = version


class CallRefused(ControlError):
    """PhotoCraft answered a call with a refusal (no document open, a missing argument)."""


def proof(token: str, label: str, client_nonce: str, server_nonce: str) -> str:
    """One side's proof of challenge authentication: HMAC-SHA256 keyed by the token's hex text, as ASCII."""
    message = f"photocraft-control-v1 {label}\n{client_nonce}\n{server_nonce}".encode()
    return hmac.new(token.encode("ascii"), message, hashlib.sha256).hexdigest()


def series(version: str) -> str:
    match = re.match(r"(\d+)\.(\d+)", version)
    return f"{match.group(1)}.{match.group(2)}" if match else version


def check_version(version: str) -> None:
    if series(version) not in SUPPORTED_VERSIONS:
        known = ", ".join(f"{s}.x" for s in SUPPORTED_VERSIONS)
        raise UnsupportedVersion(
            f"PhotoCraft {version} is not supported by this companion. It supports PhotoCraft {known}.", version
        )


class ControlClient:
    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._file = sock.makefile("rwb")
        self._next_id = 0
        self._token = ""
        self._last = time.monotonic()
        self.version = ""

    @classmethod
    def connect(cls, port: int, token: str, *, timeout: float = 120.0, host: str = "127.0.0.1") -> ControlClient:
        """Open the channel, authenticate, and refuse a PhotoCraft version this companion does not know."""
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as error:
            raise NotReachable(f"PhotoCraft does not answer on port {port} ({error.strerror or error}).") from error
        client = cls(sock)
        try:
            client._token = token
            client._authenticate(token)
            client.version = str(client.call("ui.inspect")["updates"]["currentVersion"])
            check_version(client.version)
        except BaseException:
            client.close()
            raise
        return client

    @classmethod
    def connect_with_token_file(cls, port: int, token_file: Path, **kwargs: Any) -> ControlClient:
        try:
            token = token_file.read_text().strip()
        except OSError as error:
            raise ControlError(f"The control token file {token_file} cannot be read ({error.strerror}).") from error
        return cls.connect(port, token, **kwargs)

    def _authenticate(self, token: str) -> None:
        """Challenge authentication. A server that cannot prove it holds the token gets nothing more from us."""
        client_nonce = secrets.token_hex(32)
        reply = self._exchange({"id": "challenge", "method": "auth.challenge", "params": {"clientNonce": client_nonce}})
        if not reply.get("ok"):
            raise ControlError(
                f"PhotoCraft refused the connection: {reply.get('error', 'no reason given')}. "
                "Its version may be too old for this companion."
            )
        result = reply.get("result") or {}
        server_nonce, server_proof = str(result.get("serverNonce", "")), str(result.get("serverProof", ""))
        if not hmac.compare_digest(server_proof.encode(), proof(token, "server", client_nonce, server_nonce).encode()):
            raise ControlError(
                "Whatever answers on that port cannot prove it is PhotoCraft, so nothing was sent to it."
            )
        reply = self._exchange(
            {"id": "auth", "method": "auth", "params": {"proof": proof(token, "client", client_nonce, server_nonce)}}
        )
        if not reply.get("ok"):
            raise ControlError(f"PhotoCraft refused the control token: {reply.get('error', 'no reason given')}")

    def _exchange(self, message: dict[str, Any]) -> dict[str, Any]:
        try:
            self._file.write((json.dumps(message) + "\n").encode())
            self._file.flush()
            line = self._file.readline()
        except OSError as error:
            raise ControlError(f"The connection to PhotoCraft broke ({error}).") from error
        self._last = time.monotonic()
        if not line:
            raise ControlError("PhotoCraft closed the connection.")
        try:
            reply = json.loads(line)
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise ControlError("Whatever answers on that port does not speak PhotoCraft's control protocol.")
        return reply

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Call a control method and return its result. A refusal is a ControlError with PhotoCraft's words."""
        if time.monotonic() - self._last > IDLE_RECONNECT:
            self._reconnect()
        self._next_id += 1
        reply = self._exchange({"id": self._next_id, "method": method, "params": params or {}})
        if not reply.get("ok"):
            raise CallRefused(f"PhotoCraft refused {method}: {reply.get('error', 'no reason given')}")
        return reply.get("result")

    def execute(self, command: str, params: dict[str, Any] | None = None) -> Any:
        """Run an engine command (`engine.execute`)."""
        return self.call("engine.execute", {"command": command, "params": params or {}})

    def _reconnect(self) -> None:
        """A fresh, authenticated connection to the same PhotoCraft, in place of one it may have closed."""
        host, port = self._sock.getpeername()[:2]
        timeout = self._sock.gettimeout()
        self.close()
        try:
            self._sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as error:
            raise NotReachable(f"PhotoCraft does not answer on port {port} ({error.strerror or error}).") from error
        self._file = self._sock.makefile("rwb")
        self._authenticate(self._token)

    def close(self) -> None:
        """Close quietly: a connection PhotoCraft already dropped must not hide the error that ended the work (a
        failed write leaves bytes that closing would try to flush)."""
        try:
            self._file.close()
        except OSError:
            pass
        finally:
            self._sock.close()

    def __enter__(self) -> ControlClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
