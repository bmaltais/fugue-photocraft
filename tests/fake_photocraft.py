"""A fake PhotoCraft 0.23.1 control server for the tests: it records every call and answers as the real one does.

Only what the companion uses is here. The shapes of the answers (document.inspect, ui.inspect, layer.list) were
read from a real PhotoCraft 0.23.1; a crop drops the plain selection and keeps saved channels, a duplicate keeps
the selection and becomes the active document, as there.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import secrets
import socketserver
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

TOKEN = "ab" * 32


def proof(token: str, label: str, client_nonce: str, server_nonce: str) -> str:
    """Written out here, from the protocol's text, so a slip in the companion's own copy cannot hide."""
    message = b"photocraft-control-v1 " + label.encode() + b"\n" + client_nonce.encode() + b"\n" + server_nonce.encode()
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()


class FakePhotoCraft:
    def __init__(
        self, root: Path, *, version: str = "0.23.1", port: int = 0, token: str = TOKEN, forged: bool = False
    ) -> None:
        self.root = root  # the write root; opens read from `read_root` when it is another folder
        self.read_root: Path | None = None
        self.forged = forged  # answers the challenge as one that does not hold the token
        self.auth_frames: list[dict[str, Any]] = []  # every frame received before authentication
        self.token = token
        self.version = version
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.pasted_at: list[Any] = []
        self.loaded_from: list[Any] = []  # (source document, channel) of each select.loadSelection
        self.anchors: list[Any] = []
        self.docs: list[dict[str, Any]] = []
        self.active = 0
        self.psd_size = (100, 100)  # what a file opened by app.open measures
        # (name, has a mask[, shown]), top first; default: Fill 1, Picture
        self.psd_layers: list[tuple[Any, ...]] | None = None
        self.integrations: dict[str, Any] = {
            "allowAgentControl": True,
            "connectAgents": True,
            "readRoot": "",
            "writeRoot": "",
        }
        self.duplicate_keeps_selection = version.startswith("0.23")  # 0.24's copy starts without one (#14593)
        self.coalesce = True  # whether a `coalesce` key joins an edit to the step before it, as PhotoCraft 0.23.1 does
        self.idle_close: float | None = None  # seconds: a connection quiet this long is closed, as PhotoCraft 0.24 does
        self.connections = 0
        self.plugins: dict[str, bytes] = {}  # id: the module installed with `plugin.install {data}`
        self.notices: list[dict[str, Any]] = []
        self.before_call: Callable[[str], None] | None = None  # runs before each call: what the person does meanwhile
        self._next_layer = 10
        self._lock = threading.Lock()
        owner = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                owner.connections += 1
                self.request.settimeout(owner.idle_close)
                try:
                    owner._serve(self.rfile, self.wfile)
                except TimeoutError:
                    return  # quiet too long: the connection is closed

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server(("127.0.0.1", port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # --- test helpers

    def add_document(self, name: str, width: int, height: int, selection: list[int] | None = None) -> int:
        self.docs.append(
            {
                "name": name,
                "path": name,
                "width": width,
                "height": height,
                "revision": 1,
                "history": ["Open"],
                "selection": selection,
                "channels": [],
                "layers": [self._layer("Background", "Pixel")],
                "undo": [],
                "redo": [],
                "selected": [],
                "coalesce": None,
            }
        )
        self.active = len(self.docs) - 1
        return self.active

    def edit(self, index: int, step: str) -> None:
        """The person does something in a document: one history step, which clears what there was to redo."""
        self._record(self.docs[index], step, None)

    def press(self, command: str) -> None:
        """The person picks Edit > Undo or Redo in the active document."""
        self._command(command, {})

    def names(self) -> list[str]:
        return [d["name"] for d in self.docs]

    def called(self, command: str) -> list[dict[str, Any]]:
        return [p for m, p in self.calls if m == command]

    def _record(self, doc: dict[str, Any], label: str, key: str | None) -> None:
        """One history step for an edit, unless its `coalesce` key joins it to the step before."""
        if not (self.coalesce and key and doc["coalesce"] == key):
            doc["undo"].append((doc["width"], doc["height"], copy.deepcopy(doc["layers"]), doc["selection"]))
            doc["history"].append(label)
            doc["redo"] = []
        doc["revision"] += 1
        doc["coalesce"] = key

    def _layer(
        self, name: str, kind: str, *, mask: bool = False, visible: bool = True, children: list[Any] | None = None
    ) -> dict[str, Any]:
        self._next_layer += 1
        return {
            "id": self._next_layer,
            "name": name,
            "kind": kind,
            "hasMask": mask,
            "visible": visible,
            "children": children or [],
        }

    def _walk(self, layers: list[dict[str, Any]], depth: int = 0, parent: int | None = None) -> Any:
        """Every layer, groups before their members, top first, with its depth and parent."""
        for layer in layers:
            yield layer, depth, parent
            yield from self._walk(layer["children"], depth + 1, layer["id"])

    def _find(self, doc: dict[str, Any], layer_id: int) -> dict[str, Any]:
        for layer, _, _ in self._walk(doc["layers"]):
            if layer["id"] == layer_id:
                return layer
        raise ValueError(f"no such layer {layer_id}")

    def _copy_layer(self, layer: dict[str, Any]) -> dict[str, Any]:
        children = [self._copy_layer(each) for each in layer["children"]]
        return self._layer(
            layer["name"], layer["kind"], mask=layer["hasMask"], visible=layer["visible"], children=children
        )

    # --- protocol

    def _serve(self, rfile: Any, wfile: Any) -> None:
        """Challenge authentication as PhotoCraft's control protocol describes it; no other call before it."""
        authed, nonces = False, None
        for line in rfile:
            message = json.loads(line)
            if not authed:
                self.auth_frames.append(message)
                reply, nonces, authed = self._authenticate(message, nonces)
            else:
                with self._lock:
                    reply = self._dispatch(message)
            wfile.write((json.dumps(reply) + "\n").encode())
            wfile.flush()
            if not authed and not reply["ok"]:
                return

    def _authenticate(self, message: dict[str, Any], nonces: tuple[str, str] | None) -> Any:
        denied = {"id": message.get("id"), "ok": False, "error": "authentication required"}
        params = message.get("params") or {}
        if message.get("method") == "auth.challenge" and nonces is None:
            client_nonce, server_nonce = params["clientNonce"], secrets.token_hex(32)
            token = "00" * 32 if self.forged else self.token
            result = {"serverNonce": server_nonce, "serverProof": proof(token, "server", client_nonce, server_nonce)}
            return {"id": message["id"], "ok": True, "result": result}, (client_nonce, server_nonce), False
        if message.get("method") == "auth" and nonces and params.get("proof") == proof(self.token, "client", *nonces):
            return {"id": message["id"], "ok": True, "result": {"authenticated": True}}, nonces, True
        return denied, nonces, False

    def _dispatch(self, message: dict[str, Any]) -> dict[str, Any]:
        method, params = message["method"], message.get("params") or {}
        label = f"engine.execute:{params['command']}" if method == "engine.execute" else method
        if self.before_call:
            self.before_call(label)
        self.calls.append((label, params.get("params", {}) if method == "engine.execute" else params))
        try:
            if method == "engine.execute":
                result = self._command(params["command"], params.get("params") or {})
            else:
                result = self._method(method, params)
            return {"id": message["id"], "ok": True, "result": result}
        except KeyError as error:
            return {"id": message["id"], "ok": False, "error": f"unknown or missing {error}"}
        except ValueError as error:
            return {"id": message["id"], "ok": False, "error": str(error)}

    def _method(self, method: str, params: dict[str, Any]) -> Any:
        if method == "ui.inspect":
            return {
                "updates": {"currentVersion": self.version},
                "session": {
                    "active": self.active if self.docs else None,
                    "documents": [
                        {"index": i, "name": d["name"], "path": d["path"], "revision": d["revision"]}
                        for i, d in enumerate(self.docs)
                    ],
                },
            }
        if method == "ui.notice.post" and not self.version.startswith("0.23"):  # new in 0.24
            self.notices.append(params)
            return {"id": len(self.notices)}
        if method == "app.save":
            (self.root / params["path"]).write_bytes(b"fake")
            return {"path": params["path"], "warnings": []}
        if method == "app.open":
            path = params["path"]
            if not ((self.read_root or self.root) / path).exists():
                raise ValueError(f"{path} is not there")
            index = self.add_document(Path(path).name, *self.psd_size)
            wanted = self.psd_layers or [("Fill 1", True), ("Picture", False)]
            self.docs[index]["layers"] = [
                self._layer(name, "Pixel", mask=mask, visible=(shown[0] if shown else True))
                for name, mask, *shown in wanted
            ]
            return {"name": Path(path).name, "path": path, "warnings": []}
        raise KeyError(method)

    def _command(self, command: str, p: dict[str, Any]) -> Any:
        if command == "document.inspect":
            if not self.docs:
                raise ValueError("no document is open")
            doc = self.docs[p.get("document", self.active)]
            selection = doc["selection"]
            return {
                "name": doc["name"],
                "path": doc["path"],
                "width": doc["width"],
                "height": doc["height"],
                "revision": doc["revision"],
                "history": list(doc["history"]),
                "canUndo": bool(doc["undo"]),
                "canRedo": bool(doc["redo"]),
                "hasSelection": selection is not None,
                "selectionBounds": selection,
                "layers": doc["layers"],
            }
        if command == "session.inspect":
            return {
                "active": self.active if self.docs else None,
                "documents": [
                    {"index": i, "name": d["name"], "path": d["path"], "revision": d["revision"]}
                    for i, d in enumerate(self.docs)
                ],
            }
        if command == "prefs.get":
            return self.integrations
        if command == "image.duplicate":
            src = self.docs[self.active]
            made = {**src, "name": p["name"], "path": None, "revision": 1, "history": ["Open"], "undo": [], "redo": []}
            if not self.duplicate_keeps_selection:
                made["selection"] = None
            made["layers"] = [self._layer("Background", "Pixel")]
            made["channels"] = list(src["channels"])
            self.docs.append(made)
            self.active = len(self.docs) - 1
            return {"document": self.active, "name": p["name"]}
        if command == "select.saveSelection":
            source = self.docs[self.active]
            if source["selection"] is None:
                raise ValueError("no selection")
            target = self.docs[p.get("document", self.active)]
            if (target["width"], target["height"]) != (source["width"], source["height"]):
                raise ValueError("the destination document must have the same size")
            target["channels"].append(p["name"])
            return {
                "channel": len(target["channels"]) - 1,
                "document": p.get("document", self.active),
                "name": p["name"],
            }
        if command == "image.crop":
            doc = self.docs[self.active]
            doc["width"], doc["height"], doc["selection"] = p["width"], p["height"], None
            return {"x": p["x"], "y": p["y"], "width": p["width"], "height": p["height"]}
        if command == "channel.duplicate":
            doc = self.docs[self.active]
            if p["channel"] not in doc["channels"]:
                raise ValueError("missing or unknown `channel`")
            index = self.add_document(p["name"], doc["width"], doc["height"])
            return {"document": index}
        if command == "document.activate":
            if not 0 <= p["document"] < len(self.docs):
                raise ValueError("no such document")
            self.active = p["document"]
            return None
        if command == "file.close":
            index = p["document"]
            del self.docs[index]
            self.active = min(self.active, len(self.docs) - 1) if self.active != index else max(0, index - 1)
            return None
        if command == "layer.list":
            return {
                "layers": [
                    {
                        "id": layer["id"],
                        "name": layer["name"],
                        "kind": layer["kind"],
                        "hasMask": layer["hasMask"],
                        "visible": layer["visible"],
                        "depth": depth,
                        "parent": parent,
                    }
                    for layer, depth, parent in self._walk(self.docs[p["document"]]["layers"])
                ]
            }
        if command == "layer.copyToDocument":
            source, target = self.docs[p["source"]], self.docs[p["document"]]
            wanted = [layer for layer in source["layers"] if layer["id"] in p["layers"]]
            if len(wanted) != len(p["layers"]):
                raise ValueError("no such layer")
            self._record(target, "Copy layer", p.get("coalesce"))
            copies = [self._copy_layer(layer) for layer in wanted]
            if p.get("name") and len(copies) == 1:
                copies[0]["name"] = p["name"]
            target["layers"] = [*copies, *target["layers"]]
            self.pasted_at.append(p.get("offset"))
            return {"layers": [layer["id"] for layer in copies]}
        if command == "select.loadSelection":
            source, target = self.docs[p["document"]], self.docs[self.active]
            if (source["width"], source["height"]) != (target["width"], target["height"]):
                raise ValueError("source document is not the target size")
            self._record(target, "Load Selection", None)
            target["selection"] = [0, 0, target["width"], target["height"]]
            self.loaded_from.append((p["document"], p["channel"]))
            return {"selected": True}
        if command == "layer.select":
            doc = self.docs[self.active]
            doc["selected"] = list(p["layers"])
            doc["revision"] += 1  # a click on a layer is not a history step, but it is a new revision
            return {"selected": doc["selected"]}
        if command == "layer.groupLayers":
            doc = self.docs[self.active]
            chosen = [layer for layer in doc["layers"] if layer["id"] in doc["selected"]]
            if not chosen:
                raise ValueError("no layers selected")
            self._record(doc, "Group Layers", None)
            group = self._layer(p.get("name", "Group"), "Group", children=chosen)
            at = doc["layers"].index(chosen[0])
            doc["layers"] = [layer for layer in doc["layers"] if layer not in chosen]
            doc["layers"].insert(at, group)
            return {"layer": group["id"]}
        if command == "layer.setProps":
            doc = self.docs[self.active]
            ids = p.get("layers") or [p["layer"]]
            changed = [self._find(doc, each) for each in ids]
            self._record(doc, "Layer Visibility", p.get("coalesce"))
            for layer in changed:
                if "visible" in p:
                    layer["visible"] = bool(p["visible"])
            return None
        if command == "image.canvasSize":
            doc = self.docs[self.active]
            self._record(doc, "Canvas Size", p.get("coalesce"))
            self.anchors.append(p.get("anchor"))
            doc["width"], doc["height"], doc["selection"] = p["width"], p["height"], None
            return {"width": p["width"], "height": p["height"], "offset": [0, 0]}
        if command == "plugin.install":
            data = base64.b64decode(p["data"])
            assert data.startswith(b"\x00asm")
            text = data[data.index(b'{"id"') :].decode(errors="replace")
            plugin_id = json.JSONDecoder().raw_decode(text)[0]["id"]  # the manifest, as the module carries it
            self.plugins[plugin_id] = data
            return {"id": plugin_id}
        if command == "plugin.remove":
            self.plugins.pop(p["id"])
            return {"id": p["id"]}
        if command == "edit.undo":
            doc = self.docs[self.active]
            if not doc["undo"]:
                raise ValueError("command `edit.undo` is not available right now: nothing to undo")
            doc["redo"].append((doc["width"], doc["height"], doc["layers"], doc["selection"], doc["history"][-1]))
            doc["width"], doc["height"], doc["layers"], doc["selection"] = doc["undo"].pop()
            doc["history"].pop()
            doc["revision"] += 1
            doc["coalesce"] = None
            return True
        if command == "edit.redo":
            doc = self.docs[self.active]
            if not doc["redo"]:
                raise ValueError("command `edit.redo` is not available right now: nothing to redo")
            doc["undo"].append((doc["width"], doc["height"], copy.deepcopy(doc["layers"]), doc["selection"]))
            *state, label = doc["redo"].pop()
            doc["width"], doc["height"], doc["layers"], doc["selection"] = state
            doc["history"].append(label)
            doc["revision"] += 1
            doc["coalesce"] = None
            return True
        raise KeyError(command)
