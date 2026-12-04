import pytest

from zhisway.desktop_api import runs


@pytest.mark.parametrize("outcome", ["success", "error", "cancelled"])
def test_reported_elapsed_time_runs_until_terminal_event(monkeypatch, outcome):
    clock = 0
    monkeypatch.setattr(runs, "monotonic_ns", lambda: clock, raising=False)
    run = runs.Run("workspace", "session", "run", "question", 0)
    assert run.snapshot()["elapsed_ms"] == 0

    clock = 1_000_000_000
    run.emit("run.started")
    assert run.events[-1]["elapsed_ms"] == 0

    clock += 450_000_000
    run.emit("reasoning.delta", text="thinking")
    run.emit("tool.start", call_id="tool")
    assert "elapsed_ms" not in run.events[-1]
    assert run.snapshot()["elapsed_ms"] == 450

    clock += 750_000_000
    run.emit("approval.requested", approval={"id": "approval"})
    assert run.snapshot()["elapsed_ms"] == 1200

    clock += 1_250_000_000
    run.emit("tool.end", call_id="tool")
    run.status = "stopping"
    run.emit("run.stopping")
    assert run.snapshot()["elapsed_ms"] == 2450

    clock += 50_000_000
    run.status = "finished"
    run.emit("run.finished", outcome=outcome)
    assert run.events[-1]["elapsed_ms"] == 2500

    clock += 10_000_000_000
    assert run.snapshot()["elapsed_ms"] == 2500
