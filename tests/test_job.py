import pytest

from fugue_photocraft.job import TRANSITIONS, Event, InvalidTransition, Job, State, transition

PATH = [Event.START, Event.HANDED_OUT, Event.GENERATED, Event.HANDED_BACK]


def test_a_job_walks_idle_to_done():
    job = Job(id="a", action="fill")
    seen = [job.state]
    for event in PATH:
        seen.append(job.send(event))
    assert seen == [State.IDLE, State.HANDING_OUT, State.GENERATING, State.HANDING_BACK, State.DONE]


@pytest.mark.parametrize("state", [State.IDLE, State.HANDING_OUT, State.GENERATING, State.HANDING_BACK])
def test_every_working_state_can_fail_or_be_cancelled(state):
    assert transition(state, Event.FAIL) is State.FAILED
    assert transition(state, Event.CANCEL) is State.CANCELLED


@pytest.mark.parametrize("state", [State.DONE, State.FAILED, State.CANCELLED])
@pytest.mark.parametrize("event", list(Event))
def test_a_finished_job_takes_no_event(state, event):
    assert state.final
    with pytest.raises(InvalidTransition):
        transition(state, event)


def test_a_step_cannot_be_skipped_or_repeated():
    for state, moves in TRANSITIONS.items():
        for event in PATH:
            if event not in moves:
                with pytest.raises(InvalidTransition):
                    transition(state, event)


def test_failed_keeps_its_reason_and_done_has_none():
    job = Job(id="a", action="fill")
    job.send(Event.START)
    job.send(Event.FAIL, "no model")
    assert (job.state, job.reason) == (State.FAILED, "no model")
    done = Job(id="b", action="fill")
    for event in PATH:
        done.send(event, "ignored")
    assert done.reason is None
