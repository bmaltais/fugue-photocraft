"""`fugue-photocraft status`: is PhotoCraft there, and is there something to fill? One connection, one document call."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any

from . import session as session_module
from .codes import Code
from .control import CallRefused, ControlError, UnsupportedVersion
from .crop import Box

ANSWER_WITHIN = 3.0  # seconds: a PhotoCraft busy longer than this is reported as not answering


def probe(environ: Mapping[str, str], timeout: float | None = None) -> dict[str, Any]:
    """What a panel needs to show. Never raises: each way PhotoCraft is unusable is a `reason` and a `code`."""
    report: dict[str, Any] = {
        "connected": False,
        "version": None,
        "document": None,
        "selection": None,
        "reason": None,
        "code": None,
        "binary": None,
    }
    with contextlib.suppress(session_module.NotLaunched):
        report["binary"] = session_module.photocraft_binary(environ).as_json()
    try:
        started = session_module.find(environ)
        with session_module.connect(started, timeout=timeout or ANSWER_WITHIN) as client:
            report.update(connected=True, version=client.version)
            try:
                info = client.execute("document.inspect")
            except CallRefused as refused:
                no_document = "no document" in str(refused).lower()
                report["reason"] = "No document is open in PhotoCraft." if no_document else str(refused)
                report["code"] = Code.NO_DOCUMENT if no_document else Code.REFUSED
                return report
            report["document"] = {"name": str(info["name"]), "width": int(info["width"]), "height": int(info["height"])}
            bounds = info.get("selectionBounds") if info.get("hasSelection") else None
            if bounds:
                box = Box.from_bounds(bounds)
                report["selection"] = {"x": box.x, "y": box.y, "width": box.width, "height": box.height}
            else:
                report["reason"] = "There is no selection. Select an area in PhotoCraft first."
                report["code"] = Code.NO_SELECTION
    except UnsupportedVersion as error:
        report.update(version=error.version or None, reason=str(error), code=Code.UNSUPPORTED_VERSION)
    except session_module.NotLaunched as error:
        report.update(reason=str(error), code=error.code)
    except ControlError as error:
        report.update(
            connected=False,
            version=None,
            document=None,
            selection=None,
            reason=_in_words(error),
            code=Code.NOT_ANSWERING,
        )
    except (KeyError, TypeError, ValueError):
        report.update(
            connected=False,
            version=None,
            document=None,
            selection=None,
            reason="PhotoCraft answered in a way this companion does not understand.",
            code=Code.REFUSED,
        )
    return report


def _in_words(error: ControlError) -> str:
    return "PhotoCraft did not answer in time." if isinstance(error.__cause__, TimeoutError) else str(error)


def sentence(report: Mapping[str, Any]) -> str:
    """The same report for a person at a terminal."""
    if not report["connected"]:
        return f"Not connected. {report['reason']}"
    head = f"Connected to PhotoCraft {report['version']}."
    document, selection = report["document"], report["selection"]
    if not document:
        return f"{head} {report['reason']}"
    where = f"{document['name']} ({document['width']}x{document['height']})"
    if not selection:
        return f"{head} {where}: {report['reason']}"
    size, corner = f"{selection['width']}x{selection['height']}", f"{selection['x']},{selection['y']}"
    return f"{head} {where}: a selection of {size} at {corner}."
