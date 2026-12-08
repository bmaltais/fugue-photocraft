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
NEEDS = (REQUIRED, OPTIONAL, NONE)
MAX_TITLE = 40  # characters of the prompt in the name of a document it makes
MAX_MODEL_NAME = 255  # characters of a model file's name (a path under a model folder)


@dataclass(frozen=True)
class Placement:
    """Where Fugue runs the action, and the person's yes to what that asks: `fugue canvas act`'s own flags, as given.

    Fugue decides what a place can do (a host that does not answer, a pod that is not up, a missing model, a budget):
    the companion only carries the choice, so there is one placement rule and it is Fugue's. Nothing here means
    Fugue's own placement (Automatic).
    """

    on: str | None = None  # --on: `local`, `auto` or the name of a paired host or RunPod instance
    provider: str | None = None  # --provider: a cloud service that can run the whole action
    allow_remote: tuple[str, ...] = ()  # --allow-remote: send pictures to these services, this run only
    over_budget: tuple[str, ...] = ()  # --over-budget: go past these services' monthly budget, this run only
    fetch_missing: bool = False  # --fetch-missing: a host that lacks the models gets them first, from their sources
    use_host_files: bool = False  # --use-host-files: a host's own file of the same name, this run only

    def fugue_args(self) -> list[str]:
        args: list[str] = []
        if self.on:
            args += ["--on", self.on]
        if self.provider:
            args += ["--provider", self.provider]
        for name in self.allow_remote:
            args += ["--allow-remote", name]
        for name in self.over_budget:
            args += ["--over-budget", name]
        if self.fetch_missing:
            args.append("--fetch-missing")
        if self.use_host_files:
            args.append("--use-host-files")
        return args


@dataclass(frozen=True)
class Params:
    """What the person gave on the command line."""

    prompt: str | None = None
    seed: int | None = None
    inputs: Mapping[str, str] | None = None  # `--input name=value`, by name
    count: int = 1  # how many variations to make
    placement: Placement = Placement()  # where it runs
    document: str | None = None  # `--document`: the document a door was picked in, which must still be the active one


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
    # Per choice, what the result is in PhotoCraft (a key of `results.RESULTS`), for an input that picks it (Create).
    results: Mapping[str, str] = field(default_factory=dict)
    # For an input whose choices depend on another input's value: that input's name, and the choices for each of its
    # values. `choices` stays what the default value offers, so a program that ignores this still sends a valid one.
    follows: str = ""
    choices_by: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # A whole number from `low` to `high` instead of a choice (Repaint margin, in percent); `choices` is then empty.
    # Only a value other than the default reaches Fugue, so a Fugue without the input is untouched at the default.
    bounds: tuple[int, int] | None = None
    advanced: bool = False  # for a program: shown apart from the everyday inputs (the panel's Advanced fold)
    # A number input whose Fugue argument is the number over `per` (Strength: 10 to 100 percent is `strength=0.1` to 1).
    per: int = 1
    # Only meaningful while another input has one of these values: (that input's name, its values). Outside them the
    # input is not sent to Fugue and a program shows no row for it (Expand's side and amount are for one side, its
    # orientation for a shape that has two ways round).
    when: tuple[str, tuple[str, ...]] | None = None
    silent: str = (
        ""  # the value that says nothing to Fugue: no argument is sent for it (Expand's ratio `none`: grow on a side)
    )
    as_word: bool = (
        False  # Fugue's choice is a word with a capital ("landscape" is `Landscape`), as the task bar words it
    )
    # The name of a model file instead of a choice: Fugue, not this table, knows which models fit the action (it lists
    # them in its panel, with their sizes and what is on this computer), and `canvas act` refuses a name it has not. The
    # default, "", is the action's own model and sends nothing, so a Fugue without the input is untouched.
    model: bool = False

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "choices": list(self.choices), "default": self.default}
        if self.bounds:
            out["range"] = {"min": self.bounds[0], "max": self.bounds[1]}
        if self.model:
            out["model"] = True
        if self.advanced:
            out["advanced"] = True
        if self.when:
            out["only_when"] = {"input": self.when[0], "choices": list(self.when[1])}
        if self.fugue_actions:
            out["fugue_actions"] = dict(self.fugue_actions)
        if self.results:
            out["results"] = dict(self.results)
        if self.follows:
            out["depends_on"] = {"input": self.follows, "choices": {k: list(v) for k, v in self.choices_by.items()}}
        return out

    def choices_given(self, values: Mapping[str, str]) -> tuple[str, ...]:
        """The choices that stand with the values of the other inputs."""
        return self.choices_by.get(values.get(self.follows, ""), self.choices) if self.follows else self.choices

    def problem_with(self, value: str, values: Mapping[str, str]) -> str | None:
        """Why `value` is not one this input takes, in words, or None."""
        if self.model:
            if len(value) > MAX_MODEL_NAME or not value.isprintable():
                return f"Model must be the name of a model file, not {value[:MAX_MODEL_NAME]!r}."
            return None  # whether Fugue has a model of that name is its to say, in its words, with the names it has
        if self.bounds:
            low, high = self.bounds
            if value.isascii() and value.isdigit() and low <= int(value) <= high:
                return None
            return f'{self.name.capitalize()} must be a whole number from {low} to {high}, not "{value}".'
        choices = self.choices_given(values)
        if value not in choices:
            return f'{self.name.capitalize()} must be one of {", ".join(choices)}, not "{value}".'
        return None

    def applies(self, values: Mapping[str, str]) -> bool:
        """Whether the inputs `values` leave this one meaningful."""
        return self.when is None or values.get(self.when[0]) in self.when[1]

    def fugue_args(self, value: str, values: Mapping[str, str] | None = None) -> list[str]:
        if values is not None and not self.applies(values):
            return []  # the choice that makes it meaningful is not made: Fugue is not told
        if self.silent and value == self.silent:
            return []
        if self.model and value == self.default:
            return []  # the action's own model: Fugue is not told
        if self.bounds and int(value) == int(self.default):
            return []  # the default changes nothing: Fugue is not told
        said = f"{int(value) / self.per:g}" if self.bounds and self.per > 1 else value.removesuffix(self.strip)
        return [part.format(said.capitalize() if self.as_word else said) for part in self.fugue]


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
    # The result replaces the picture rather than covering part of it (Cutout): the layers it was made from are hidden
    # in the same history step, so the background is gone at once and one undo brings it back.
    hides_picture: bool = False
    document_name: str = ""  # the new document's name, for a result that is one: {name} and every input's name
    count_max: int = 1  # how many variations one run can make; 1 for an action that makes one result
    group: str = ""  # the name of the group several variations land in
    # Fugue reads no pixel of the picture (Create): it gets a blank canvas and only the selection's mask is handed over.
    blank: bool = False
    # The whole picture is handed over, selection or not (Select): the mask that comes back is the picture's size, so it
    # can become PhotoCraft's selection as it is, and Fugue looks in the area exactly as it does in its own window.
    whole: bool = False
    # `--set KEY=VALUE` of `fugue canvas act`, as given: an own workflow's inputs, which Fugue checks in its own words.
    sets: tuple[tuple[str, str], ...] = ()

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
            if problem := known[name].problem_with(value, values):
                return problem
        return None

    def action_for(self, params: Params) -> str:
        """The Fugue action to run: the chosen method's, else the row's."""
        values = self.values(params)
        for item in self.inputs:
            if item.fugue_actions:
                return item.fugue_actions[values[item.name]]
        return self.fugue_action

    def result_for(self, params: Params) -> str:
        """What the result is in PhotoCraft: the chosen one's, else the row's."""
        values = self.values(params)
        for item in self.inputs:
            if item.results:  # a value that is none of the choices is the person's mistake, said by `problems`
                return item.results.get(values[item.name], self.result)
        return self.result

    def selection_for(self, params: Params) -> str:
        """What this run asks of the selection: a new document of its own is not made in the selection."""
        return NONE if self.result_for(params) == "document" else self.selection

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
            args += item.fugue_args(values[item.name], values)
        for key, value in self.sets:
            args += ["--set", f"{key}={value}"]
        if self.on_layer:
            args += ["--layer", self.base_name]
        return args + params.placement.fugue_args()

    def title(self, name: str, params: Params) -> str:
        """The name of a `document` result: {name} (the picture's), {prompt} (its first words), every input."""
        said = " ".join((params.prompt or "").split())
        if len(said) > MAX_TITLE:
            cut = said[:MAX_TITLE]
            said = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(",;:.") + "…"
        return self.document_name.format(name=name, prompt=said, **self.values(params))


REPAINT_MARGIN = Input(
    "repaint_margin", (), "0", ("--set", "repaint_margin={}"), bounds=(0, 50), advanced=True
)  # percent of the selection's larger side the mask grows by; the input of the Generative fill and Remove actions

# Percent: how far the area is redrawn. It is Fugue's Generative fill strength, the sampler's noise level (0.1 to 1);
# 100 is the full redraw that Fill always made, and the default sends nothing.
STRENGTH = Input("strength", (), "100", ("--set", "strength={}"), bounds=(10, 100), advanced=True, per=100)

# The model of the action's diffusion model input (`--set model=NAME` of `fugue canvas act`): a file name from the ones
# Fugue lists for the action. Only the actions whose Fugue template has a `model` input and whose work is the same with
# another file of the model's family (Fill, Remove, Expand, Create); Remove too, now that it is Klein alone.
MODEL = Input("model", (), "", ("--set", "model={}"), advanced=True, model=True)

WORKFLOW = "workflow"  # the route for the person's own workflows: `run workflow`, its Action built from flags
WORKFLOW_RESULTS = ("layer", "document", "selection")  # what an own workflow's result can be (Fugue reads its graph)
MAX_VARIATIONS = 4


def workflow(
    fugue_action: str, result: str, selection: str, title: str, sets: tuple[tuple[str, str], ...] = ()
) -> Action:
    """An own workflow, as Fugue's panel describes it: what it runs, what it makes, what it asks of the selection, and
    its name, which names the group of its variations and a document it makes. A prompt and a seed are sent when given:
    Fugue's panel gives them only to a workflow that takes them."""
    return Action(
        WORKFLOW,
        fugue_action,
        selection=selection,
        prompt=OPTIONAL,
        seed=True,
        result=result,
        document_name=title.replace("{", "{{").replace("}", "}}"),  # the person's words, not a format
        count_max=1 if result == "selection" else MAX_VARIATIONS,
        group=title,
        whole=result == "selection",  # a mask the picture's size, as Select's
        sets=sets,
    )


ACTIONS: dict[str, Action] = {
    action.name: action
    for action in (
        Action(
            "fill",
            "generative-fill",
            selection=REQUIRED,
            prompt=OPTIONAL,  # empty: Fugue fills the area from its surroundings (OpenFill's empty prompt)
            seed=True,
            result="layer",
            inputs=(STRENGTH, REPAINT_MARGIN, MODEL),
            count_max=4,
            group="Generative Fill",
        ),
        Action(
            "remove",
            "remove",
            selection=REQUIRED,
            prompt=NONE,
            seed=True,
            result="layer",
            inputs=(REPAINT_MARGIN, MODEL),
        ),
        Action(
            "expand",
            "expand",
            selection=NONE,
            prompt=OPTIONAL,
            seed=True,
            result="grow",
            inputs=(
                # How the canvas grows: on one side by an amount (`none`), or to a shape, centred (Fugue's `--ratio`).
                Input(
                    "ratio",
                    ("none", "original", "1:1", "5:4", "4:3", "3:2", "16:9"),
                    "none",
                    ("--ratio", "{}"),
                    silent="none",
                ),
                Input(
                    "orientation",
                    ("landscape", "portrait"),
                    "landscape",
                    ("--orientation", "{}"),
                    when=("ratio", ("5:4", "4:3", "3:2", "16:9")),
                ),
                Input(
                    "side", ("left", "right", "top", "bottom"), "right", ("--expand", "{}"), when=("ratio", ("none",))
                ),
                Input("amount", ("25%", "50%"), "25%", ("--percent", "{}"), strip="%", when=("ratio", ("none",))),
                MODEL,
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
            hides_picture=True,
        ),
        Action(  # Select by words: what is named becomes PhotoCraft's selection; a selection is the area to look in
            "select",
            "select-words",
            selection=OPTIONAL,
            prompt=REQUIRED,
            seed=False,
            result="selection",
            whole=True,
        ),
        Action(  # Select subject: the main subject of the whole picture (Fugue takes no area: a selection stays)
            "select-subject",
            "select-subject",
            selection=NONE,
            prompt=NONE,
            seed=False,
            result="selection",
            whole=True,
        ),
        Action(
            "create",
            "create",
            selection=OPTIONAL,  # a layer is made in the selection if there is one, else over the picture
            prompt=REQUIRED,
            seed=True,
            result="document",
            inputs=(
                Input("size", ("square", "landscape", "portrait"), "square", ("--set", "size={}"), as_word=True),
                Input(
                    "result_as",
                    ("image", "layer"),
                    "image",
                    (),
                    fugue_actions={"image": "create", "layer": "create-layer"},
                    results={"image": "document", "layer": "layer"},
                ),
                MODEL,
            ),
            document_name="{prompt}",
            margin=0,  # the layer is the selection's box: no context is handed over
            blank=True,  # a picture from words reads no pixel of the document
            count_max=4,
            group="Create",
        ),
        # The marker a newer Fugue reads to offer the person's own workflows through `run workflow`. It has no words in
        # an older Fugue's panel, which hides it, and `run workflow` builds the Action it runs from its flags.
        workflow(WORKFLOW, "layer", OPTIONAL, ""),
    )
}
