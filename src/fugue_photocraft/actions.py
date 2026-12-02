"""What each action needs and the Fugue canvas action it runs.

One row per action. A new action is a new row, not a new branch in the flow.
"""

from __future__ import annotations

from dataclasses import dataclass

from .crop import CONTEXT_MARGIN


@dataclass(frozen=True)
class Params:
    """What the person gave on the command line."""

    prompt: str | None = None
    seed: int | None = None


@dataclass(frozen=True)
class Action:
    name: str
    fugue_action: str  # an id from `fugue canvas actions`
    needs_prompt: bool
    needs_selection: bool
    takes_seed: bool = True
    margin: int = CONTEXT_MARGIN  # context handed over around the selection, in pixels

    def problems(self, params: Params, has_selection: bool) -> str | None:
        """Why this cannot run, in words for the person, or None."""
        if self.needs_selection and not has_selection:
            return "There is no selection. Select an area in PhotoCraft first."
        if self.needs_prompt and not (params.prompt and params.prompt.strip()):
            return "This needs a prompt: give one with --prompt."
        return None

    def fugue_args(self, params: Params) -> list[str]:
        """The `fugue canvas act` arguments after the canvas id and the action id."""
        args: list[str] = []
        if self.needs_prompt and params.prompt:
            args += ["--prompt", params.prompt]
        if self.takes_seed and params.seed is not None:
            args += ["--seed", str(params.seed)]
        return args


ACTIONS: dict[str, Action] = {
    "fill": Action(name="fill", fugue_action="generative-fill", needs_prompt=True, needs_selection=True),
}
