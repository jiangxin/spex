"""Exercise step timing with deterministic timestamps."""

import pytest
import step_timing as timing

START = "2026-12-22T23:58:00+08:00"
LAST = "2026-12-22T16:03:00+00:00"
RESUME = "2026-12-23T00:33:00+08:00"
END = "2026-12-23T00:36:00+08:00"


@pytest.mark.parametrize("exit_kind, seconds", [
    ("release", 480), ("wait", 2280), ("takeover", 480),
])
def test_intervals(exit_kind, seconds):
    task = {}
    assert timing.start(task, START, "first")
    assert timing.touch(task, LAST)
    if exit_kind == "release":
        assert timing.stop(task, LAST)
        assert not timing.stop(task, RESUME)
    assert timing.start(task, RESUME, "first" if exit_kind == "wait" else "second") == (
        exit_kind != "wait"
    )
    assert timing.elapsed_seconds(task["timing"], END) == seconds
    assert timing.stop(task, END)
    assert task["timing"]["estimated"] == (exit_kind == "takeover")
    assert timing.elapsed_seconds(task["timing"], START) == seconds
    assert not timing.touch(task, END)


def test_unknown_and_reversed_times():
    task = {"completed_at": END}
    assert not timing.start(task, START, "first")
    assert timing.timing_of(task) is None
    task = {}
    timing.start(task, LAST, "first")
    assert timing.elapsed_seconds(task["timing"], START) == 0
    task["timing"]["running_since"] = "invalid"
    assert timing.timing_of(task) is None
