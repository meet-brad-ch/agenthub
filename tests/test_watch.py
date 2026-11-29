"""Listener outages under a deterministic clock and recovery through the actual channel."""
import io

from agenthub.core import PostRequest
from agenthub.viewer import ViewerState
from agenthub.watch import Watchdog


def test_watchdog_rearms_and_ignores_interrupted_gap():
    now = [0]
    monitor = Watchdog(5, clock=lambda: now[0])
    gap = {"engineer": (1, "#1")}
    assert monitor.observe(gap) == []
    now[0] = 4
    assert monitor.observe({}) == []
    now[0] = 5
    assert monitor.observe(gap) == []
    now[0] = 10
    assert [n.kind for n in monitor.observe(gap)] == ["alert"]
    assert monitor.observe(gap) == []
    assert [n.kind for n in monitor.observe({})] == ["recovered"]
    assert monitor.observe(gap) == []
    now[0] = 15
    assert [n.kind for n in monitor.observe(gap)] == ["alert"]


def test_view_alerts_do_not_consume_delivery(hub):
    state = ViewerState(hub, grace_s=0)
    assert state.snapshot(0)["alerts"] == []
    hub.send(PostRequest("scientist", "message", "pending", to="engineer"))
    cursors = hub.cursors()
    assert state.snapshot(0)["alerts"] == ["engineer"]
    assert state.snapshot(1)["notices"] == []
    assert hub.cursors() == cursors
    assert [e.body for e in hub.next("engineer", 1, io.StringIO())] == ["pending"]
    result = state.snapshot(1)
    assert result["alerts"] == []
    assert [n["kind"] for n in result["notices"]] == ["recovered"]
