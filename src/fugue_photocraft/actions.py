"""What each action needs and the Fugue canvas action it runs.

One row per action. A new action is a new row, not a new branch in the flow. What differs between rows is data
(`selection`, `prompt`, `inputs`); what differs in the result is a `result` kind, and each kind has one handler in
`results.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .crop import CONTEXT_MARGIN

REQUIRED, OPTIONAL, NONE = "required", "optional", "none"


@dataclass(frozen=True)
class Params:
    """What the person gave on the command line."""

    prompt: str | None = None
    seed: int | None = None
    inputs: Mapping[str, str] | None = None  # `--input name=value`, by name
    count: int = 1  # how many variations to make


@dataclass(frozen=True)
class Input:
    """A choice the person makes, and the `fugue canvas act` arguments it becomes."""

    name: str
    choices: tuple[str, ...]
    default: str
    fugue: tuple[str, ...]  # arguments for `fugue canvas act`; "{}" stands for the value
    strip: str = ""  # a suffix taken off the value before Fugue gets it ("25%" is `--percent 25`)
    # Per choice, the Fugue action it runs (an id from `fugue canvas actions`), for an input that picks the method.
    fugue_actions: Mapping[str, str] = field(default_factory=dict)
    # For an input whose choices depend on another input's value: that input's name, and the choices for each of its
    # values. `choices` stays what the default value offers, so a program that ignores this still sends a valid one.
    follows: str = ""
    choices_by: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "choices": list(self.choices), "default": self.default}
        if self.fugue_actions:
            out["fugue_actions"] = dict(self.fugue_actions)
        if self.follows:
            out["depends_on"] = {"input": self.follows, "choices": {k: list(v) for k, v in self.choices_by.items()}}
        return out

    def choices_given(self, values: Mapping[str, str]) -> tuple[str, ...]:
        """The choices that stand with the values of the other inputs."""
        return self.choices_by.get(values.get(self.follows, ""), self.choices) if self.follows else self.choices

    def fugue_args(self, value: str) -> list[str]:
        return [part.format(value.removesuffix(self.strip)) for part in self.fugue]


@dataclass(frozen=True)
class Action:
    name: str
    fugue_action: str  # an id from `fugue canvas actions`; for a row with a method input, the default method's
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
    count_max: int = 1  # how many variations one run can make; 1 for an action that makes one result
    group: str = ""  # the name of the group several variations land in

    def as_json(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "name": self.name,
            "fugue_action": self.fugue_action,
            "selection": self.selection,
            "prompt": self.prompt,
            "seed": self.seed,
            "inputs": [item.as_json() for item in self.inputs],
            "result": self.result,
        }
        if self.count_max > 1:  # absent for an action that makes one result: the panel shows no count control
            row["count"] = {"max": self.count_max}
        return row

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
        if params.count != 1 and not 1 <= params.count <= self.count_max:
            if self.count_max == 1:
                return f"{self.name.capitalize()} makes one result: leave --count out."
            return f"--count is a number from 1 to {self.count_max}, not {params.count}."
        known = {item.name: item for item in self.inputs}
        for name in params.inputs or {}:
            if name not in known:
                has = f"Its inputs are {', '.join(known)}." if known else f"{self.name.capitalize()} takes no inputs."
                return f'{self.name.capitalize()} has no input "{name}". {has}'
        values = self.values(params)
        for name, value in (params.inputs or {}).items():
            item = known[name]
            choices = item.choices_given(values)
            if value not in choices:
                return f'{item.name.capitalize()} must be one of {", ".join(choices)}, not "{value}".'
        return None

    def action_for(self, params: Params) -> str:
        """The Fugue action to run: the chosen method's, else the row's."""
        values = self.values(params)
        for item in self.inputs:
            if item.fugue_actions:
                return item.fugue_actions[values[item.name]]
        return self.fugue_action

    def fugue_args(self, params: Params) -> list[str]:
        """The `fugue canvas act` arguments after the canvas id and the action id."""
        args: list[str] = []
        if self.prompt != NONE and params.prompt and params.prompt.strip():
            args += ["--prompt", params.prompt]
        if self.seed and params.seed is not None:
            args += ["--seed", str(params.seed)]
        if params.count > 1:  # Fugue runs it N times: seeds s, s+1, ... when one was given, else a random one each
            args += ["--count", str(params.count)]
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
        Action(
            "fill",
            "generative-fill",
            selection=REQUIRED,
            prompt=REQUIRED,
            seed=True,
            result="layer",
            count_max=4,
            group="Generative Fill",
        ),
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
            inputs=(
                Input(
                    "method",
                    ("fast", "best"),
                    "fast",
                    (),
                    fugue_actions={"fast": "upscale", "best": "upscale-best-detail"},
                ),
                Input(
                    "scale",
                    ("2x", "4x"),
                    "2x",
                    ("--set", "scale={}"),
                    follows="method",
                    choices_by={"fast": ("2x", "4x"), "best": ("2x", "3x")},
                ),
            ),
            document_name="{name} (upscaled {scale})",
        ),
        Action(
            "cutout",
            "remove-background-action",
            selection=OPTIONAL,
            prompt=NONE,
            seed=False,
            result="layer",
            base_name="Cutout",
            on_layer=True,
        ),
    )
}
