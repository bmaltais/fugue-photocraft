"""What each action needs and the Fugue canvas action it runs.

One row per action. A new action is a new row, not a new branch in the flow. What differs between rows is data
(`selection`, `prompt`, `inputs`); what differs in the result is a `result` kind, and each kind has one handler in
`results.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .crop import CONTEXT_MARGIN

REQUIRED, OPTIONAL, NONE = "required", "optional", "none"


@dataclass(frozen=True)
class Params:
    """What the person gave on the command line."""

    prompt: str | None = None
    seed: int | None = None
    inputs: Mapping[str, str] | None = None  # `--input name=value`, by name


@dataclass(frozen=True)
class Input:
    """A choice the person makes, and the `fugue canvas act` arguments it becomes."""

    name: str
    choices: tuple[str, ...]
    default: str
    fugue: tuple[str, ...]  # arguments for `fugue canvas act`; "{}" stands for the value
    strip: str = ""  # a suffix taken off the value before Fugue gets it ("25%" is `--percent 25`)

    def as_json(self) -> dict[str, Any]:
        return {"name": self.name, "choices": list(self.choices), "default": self.default}

    def fugue_args(self, value: str) -> list[str]:
        return [part.format(value.removesuffix(self.strip)) for part in self.fugue]


@dataclass(frozen=True)
class Action:
    name: str
    fugue_action: str  # an id from `fugue canvas actions`
    selection: str  # required, optional or none: whether PhotoCraft's selection bounds the work
    prompt: str  # required, optional or none
    seed: bool
    result: str  # what the result is in PhotoCraft: a key of `results.RESULTS`
    inputs: tuple[Input, ...] = ()
    margin: int = CONTEXT_MARGIN  # context handed over around the selection, in pixels
    base_name: str = (
        "Picture"  # the handed-over picture's layer is named so; where Fugue changes it, it comes back by it
    )
    on_layer: bool = False  # Fugue's action works on a layer and wants `--layer`
    document_name: str = ""  # the new document's name, for a result that is one: {name} and every input's name

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "fugue_action": self.fugue_action,
            "selection": self.selection,
            "prompt": self.prompt,
            "seed": self.seed,
            "inputs": [item.as_json() for item in self.inputs],
            "result": self.result,
        }

    def values(self, params: Params) -> dict[str, str]:
        """The value of every input: what the person gave, else its default."""
        given = params.inputs or {}
        return {item.name: given.get(item.name, item.default) for item in self.inputs}

    def problems(self, params: Params, has_selection: bool) -> str | None:
        """Why this cannot run, in words for the person, or None."""
        if self.selection == REQUIRED and not has_selection:
            return "There is no selection. Select an area in PhotoCraft first."
        if self.prompt == REQUIRED and not (params.prompt and params.prompt.strip()):
            return "This needs a prompt: give one with --prompt."
        known = {item.name: item for item in self.inputs}
        for name, value in (params.inputs or {}).items():
            item = known.get(name)
            if item is None:
                has = f"Its inputs are {', '.join(known)}." if known else f"{self.name.capitalize()} takes no inputs."
                return f'{self.name.capitalize()} has no input "{name}". {has}'
            if value not in item.choices:
                return f'{item.name.capitalize()} must be one of {", ".join(item.choices)}, not "{value}".'
        return None

    def fugue_args(self, params: Params) -> list[str]:
        """The `fugue canvas act` arguments after the canvas id and the action id."""
        args: list[str] = []
        if self.prompt != NONE and params.prompt and params.prompt.strip():
            args += ["--prompt", params.prompt]
        if self.seed and params.seed is not None:
            args += ["--seed", str(params.seed)]
        values = self.values(params)
        for item in self.inputs:
            args += item.fugue_args(values[item.name])
        if self.on_layer:
            args += ["--layer", self.base_name]
        return args

    def title(self, name: str, params: Params) -> str:
        """The name of the document a `document` result becomes."""
        return self.document_name.format(name=name, **self.values(params))


ACTIONS: dict[str, Action] = {
    action.name: action
    for action in (
        Action("fill", "generative-fill", selection=REQUIRED, prompt=REQUIRED, seed=True, result="layer"),
        Action("remove", "remove", selection=REQUIRED, prompt=NONE, seed=True, result="layer"),
        Action(
            "expand",
            "expand",
            selection=NONE,
            prompt=OPTIONAL,
            seed=True,
            result="grow",
            inputs=(
                Input("side", ("left", "right", "top", "bottom"), "right", ("--expand", "{}")),
                Input("amount", ("25%", "50%"), "25%", ("--percent", "{}"), strip="%"),
            ),
        ),
        Action(
            "upscale",
            "upscale",
            selection=NONE,
            prompt=NONE,
            seed=False,
            result="document",
            inputs=(Input("scale", ("2x", "4x"), "2x", ("--set", "scale={}")),),
            document_name="{name} (upscaled {scale})",
        ),
        Action(
            "cutout",
            "remove-background-action",
            selection=OPTIONAL,
            prompt=NONE,
            seed=False,
            result="layer",
            margin=0,
            base_name="Cutout",
            on_layer=True,
        ),
    )
}
