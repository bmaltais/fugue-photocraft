"""The reasons `status` gives for PhotoCraft not being usable, and the one refusal of `run` a program acts on, as a
closed set. A program matches on these, never on the words of a reason."""

from __future__ import annotations

from enum import Enum


class Code(str, Enum):  # not StrEnum: that is Python 3.11, and a str member serializes as its value
    NOT_LAUNCHED = "not_launched"  # nothing to connect to: no agent link, no `launch`
    AGENT_LINK_OFF = "agent_link_off"  # PhotoCraft is running but is not letting programs in
    NOT_ANSWERING = "not_answering"  # gone, or no answer in time
    UNSUPPORTED_VERSION = "unsupported_version"
    NO_DOCUMENT = "no_document"
    NO_SELECTION = "no_selection"
    REFUSED = "refused"  # a refused document call, or an answer this companion cannot read
    DOCUMENT_CHANGED = "document_changed"  # `run --document`: the person switched documents after picking a door
