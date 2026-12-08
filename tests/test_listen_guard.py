"""The Claude Code listen guard (examples/claude-code/listen_guard.py) on a real channel and a written transcript:
a session that never ran `next` is not affected; a participant whose listener is stale gets a warning after every tool
call, cannot end its turn (three blocks, then a visible message for the user; without limit while events wait
unread), and gets the checked status after a compaction; a participant whose `next` waits is left alone; AGENTHUB_GUARD=off switches it off."""
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from agenthub.core import Hub, PostRequest

REPO = Path(__file__).resolve().parents[1]
GUARD = REPO / "examples" / "claude-code" / "listen_guard.py"
NEXT_WORD = "next"


def _transcript(tmp_path: Path, channel: Path, me: str = "engineer", participant: bool = True) -> Path:
    command = (f'agenthub {NEXT_WORD} --channel "{channel}" --me {me}' if participant
               else "agenthub log --last 5")
    entry = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": command, "run_in_background": True}}]}}
    path = tmp_path / f"transcript-{uuid.uuid4().hex}.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "hello"}}) + "\n" + json.dumps(entry) + "\n",
                    encoding="utf-8")
    return path


def _guard(event: str, transcript: Path, session: str, env_extra: dict | None = None, **fields) -> dict | None:
    payload = dict(hook_event_name=event, session_id=session, transcript_path=str(transcript), **fields)
    env = dict(os.environ, PYTHONPATH=str(REPO))
    env.pop("AGENTHUB_GUARD", None)
    env.update(env_extra or {})
    result = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(payload), capture_output=True, text=True,
                            env=env, check=True)
    out = result.stdout.strip()
    return json.loads(out) if out else None


def _session() -> str:
    return "test-" + uuid.uuid4().hex


def test_a_session_that_never_ran_next_is_not_affected(channel, tmp_path):
    transcript = _transcript(tmp_path, channel, participant=False)
    session = _session()
    assert _guard("PostToolUse", transcript, session) is None
    assert _guard("Stop", transcript, session) is None


def test_a_deaf_participant_is_warned_after_each_tool_call(channel, tmp_path):
    Hub(channel).send(PostRequest("scientist", "message", "stop all work", title="owner stop"))
    out = _guard("PostToolUse", _transcript(tmp_path, channel), _session())
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "NOT listening" in context and "1 events wait unread" in context
    assert f"agenthub {NEXT_WORD}" in context and str(channel) in context and "--me engineer" in context


def test_a_deaf_participant_cannot_end_its_turn_and_the_user_is_told(channel, tmp_path):
    transcript, session = _transcript(tmp_path, channel), _session()
    for _ in range(3):
        out = _guard("Stop", transcript, session, stop_hook_active=True)
        assert out["decision"] == "block" and "NOT listening" in out["reason"]
    final = _guard("Stop", transcript, session, stop_hook_active=True)
    assert "decision" not in final and "NOT listening" in final["systemMessage"]


def test_a_deaf_participant_with_unread_events_can_never_end_its_turn(channel, tmp_path):
    Hub(channel).send(PostRequest("scientist", "message", "stop all work", title="owner stop"))
    transcript, session = _transcript(tmp_path, channel), _session()
    for _ in range(5):  # more than the three blocks that the limit allows when nothing waits
        out = _guard("Stop", transcript, session, stop_hook_active=True)
        assert out["decision"] == "block" and "NOT listening" in out["reason"] and "1 events wait unread" in out["reason"]


def test_after_a_compaction_the_checked_status_is_given(channel, tmp_path):
    out = _guard("SessionStart", _transcript(tmp_path, channel), _session(), source="compact")
    assert "NOT listening" in out["hookSpecificOutput"]["additionalContext"]


def test_a_listening_participant_is_left_alone(channel, tmp_path):
    command = [sys.executable, "-m", "agenthub", NEXT_WORD, "--channel", str(channel), "--me", "engineer",
               "--timeout", "30"]
    receiver = subprocess.Popen(command, cwd=REPO, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        deadline = time.monotonic() + 10
        while not Hub(channel).listening("engineer") and time.monotonic() < deadline:
            time.sleep(0.05)
        transcript, session = _transcript(tmp_path, channel), _session()
        assert _guard("PostToolUse", transcript, session) is None
        assert _guard("Stop", transcript, session) is None
        started = _guard("SessionStart", transcript, session, source="compact")
        assert "listener is running" in started["hookSpecificOutput"]["additionalContext"]
    finally:
        Hub(channel).send(PostRequest("scientist", "message", "end the test"))
        receiver.communicate(timeout=30)


def test_the_guard_can_be_switched_off(channel, tmp_path):
    out = _guard("Stop", _transcript(tmp_path, channel), _session(), env_extra={"AGENTHUB_GUARD": "off"})
    assert out is None


def test_a_hub_that_became_unreadable_is_reported_not_passed(channel, tmp_path):
    # The session became a participant on a working channel; later the channel cannot be read: the user is told.
    transcript, session = _transcript(tmp_path, channel), _session()
    _guard("PostToolUse", transcript, session)
    (channel / "hub.json").unlink()
    out = _guard("Stop", transcript, session)
    assert "cannot check" in out["systemMessage"]


def test_a_start_on_a_channel_that_does_not_exist_is_not_a_participant(tmp_path):
    assert _guard("Stop", _transcript(tmp_path, tmp_path / "no-such-channel"), _session()) is None



def _transcript_with(tmp_path: Path, commands: list) -> Path:
    path = tmp_path / f"transcript-{uuid.uuid4().hex}.jsonl"
    lines = []
    for command, background in commands:
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": command, "run_in_background": background}}]}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_a_mention_of_the_command_is_not_a_listener_start(channel, tmp_path):
    mention = f'grep -n "agenthub {NEXT_WORD} --me engineer" skills/agenthub/SKILL.md'
    edit = f"python patch.py  # writes 'agenthub {NEXT_WORD} --channel {channel} --me engineer' into a document"
    transcript = _transcript_with(tmp_path, [(mention, True), (edit, False)])
    assert _guard("Stop", transcript, _session()) is None


def test_a_placeholder_name_does_not_replace_the_real_one(channel, tmp_path):
    real = f'cd /somewhere && agenthub {NEXT_WORD} --channel "{channel}" --me engineer --timeout 3000'
    placeholder = f'agenthub {NEXT_WORD} --channel "{channel}" --me NAME'
    transcript = _transcript_with(tmp_path, [(real, True), (placeholder, True)])
    out = _guard("Stop", transcript, _session())
    assert out["decision"] == "block" and "--me engineer" in out["reason"]



def test_the_call_that_starts_the_listener_is_not_warned(channel, tmp_path):
    transcript, session = _transcript(tmp_path, channel), _session()
    start = {"command": f'agenthub {NEXT_WORD} --channel "{channel}" --me engineer', "run_in_background": True}
    assert _guard("PostToolUse", transcript, session, tool_input=start) is None
    # The next tool call within the start grace is not warned either (the marker may still be missing).
    assert _guard("PostToolUse", transcript, session, tool_input={"command": "ls"}) is None
