"""Report a missing AgentHub listener to the Claude Code participant and, after repeated stop attempts, the user.

Register it for three events (see docs/clients.md):
- PostToolUse: after every tool call, when the session's own listener is stale, the agent gets a warning in its context
  with the unread count and the exact command to run.
- Stop: the turn cannot end while the listener is stale. While events wait unread for the participant, the turn is
  blocked without limit: a participant must never end a turn deaf with messages waiting. When nothing waits, after
  MAX_BLOCKS consecutive blocks with the listener still stale, the stop is allowed (no endless loop) and the USER gets
  a visible message instead.
- SessionStart (after a compaction or a resume): the agent gets the checked status, so a summary cannot carry an old
  "listening" claim.

Which session is a participant: one whose transcript holds a Bash or PowerShell call of `agenthub next` with `--me`;
its channel is that call's `--channel` (else AGENTHUB_CHANNEL). Other sessions are not affected. The check is the
hub's own: the listening marker of that channel and name (fresh within 15 s while `next` waits), not a process list.
Set AGENTHUB_GUARD=off to switch the hook off for one session.
"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from contextlib import suppress

MAX_BLOCKS = 3
START_GRACE_S = 10.0  # a `next` just started needs about a second to write its first marker
STOP_RECHECK_S = 5.0  # at a Stop, a stale listener is checked again for this long before the turn is blocked
# A real start of the listener: the command (or one part of it after `&&`, `;` or `||`, with optional VAR=value
# prefixes) begins with `agenthub next` or `python -m agenthub next`. A command that only mentions the words (an edit,
# a grep, a document) is not a start.
NEXT_PATTERN = re.compile(r"(?:^|&&|;|\|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
                          r"(?:agenthub(?:\.exe)?|\S*python\S*\s+-m\s+agenthub)\s+next\b")
ME_PATTERN = re.compile(r"--me[\s=]+([A-Za-z][A-Za-z0-9_-]{0,31})")
CHANNEL_PATTERN = re.compile(r"""--channel[\s=]+(?:"([^"]+)"|'([^']+)'|(\S+))""")
SHELL_TOOLS = ("Bash", "PowerShell")
STATE_DIR = Path(tempfile.gettempdir()) / "agenthub-guard"


class SessionState:
    """Per session: the participant found so far, how far the transcript was read, and the consecutive Stop blocks."""

    def __init__(self, session_id: str) -> None:
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")
        self.path = STATE_DIR / f"{safe}.json"
        self.data = {"offset": 0, "me": "", "channel": "", "blocks": 0}
        if self.path.exists():
            with suppress(ValueError):  # Rebuild damaged state from the transcript.
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


class Transcript:
    """The `agenthub next` calls of a session, read from its transcript (JSONL) from a byte offset on."""

    @staticmethod
    def commands(path: Path, offset: int):
        """Yield (command, new offset) for each Bash/PowerShell tool call after `offset`; complete lines only."""
        with path.open("rb") as handle:
            handle.seek(offset)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # A line still being written: read it next time.
                offset += len(raw)
                yield from Transcript.background_calls(raw, offset)
                yield None, offset

    @staticmethod
    def shell_tool(block):
        return isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in SHELL_TOOLS

    @staticmethod
    def background_calls(raw: bytes, offset: int):
        if b"tool_use" not in raw or b"agenthub" not in raw:
            return
        try:
            entry = json.loads(raw)
        except ValueError:
            return
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, list):
            for block in content:
                if Transcript.shell_tool(block):
                    tool_input = block.get("input") or {}
                    if tool_input.get("run_in_background"):
                        yield str(tool_input.get("command", "")), offset

    @staticmethod
    def update(state: SessionState, path: Path) -> None:
        """Read the new part of the transcript; keep the last `agenthub next` participant and channel."""
        if not path.is_file():
            return
        if path.stat().st_size < state.data["offset"]:
            state.data["offset"] = 0  # A new transcript file under the same name.
        for command, offset in Transcript.commands(path, state.data["offset"]):
            state.data["offset"] = offset
            if command:
                Transcript.identify(state, command)

    @staticmethod
    def identify(state: SessionState, command: str) -> None:
        if not NEXT_PATTERN.search(command):
            return
        names = ME_PATTERN.findall(command)
        channels = CHANNEL_PATTERN.findall(command)
        channel = next(filter(None, channels[-1])) if channels else os.environ.get("AGENTHUB_CHANNEL", "")
        if names and channel and known_participant(channel, names[-1]):
            state.data.update(me=names[-1], channel=channel)


def known_participant(channel: str, me: str) -> bool:
    """True when the channel's hub.json names `me` (a placeholder such as NAME is not a participant). When the
    `agenthub` package cannot be imported the name cannot be verified: it is kept, so the failure is reported later
    instead of making the session look like a non-participant."""
    try:
        from agenthub.core import Hub
    except ImportError:
        return True
    try:
        Hub(Path(channel)).participant(me)
        return True
    except Exception:  # noqa: BLE001  (an unknown name or channel is not this session's listener)
        return False


def check(channel: str, me: str):
    """(the hub's own status of `me`, None) or (None, the reason it cannot be read)."""
    try:
        from agenthub.core import Hub
        return Hub(Path(channel)).status(me), ""
    except Exception as error:  # noqa: BLE001  (the hook must never break the session; the user is told instead)
        return None, f"{type(error).__name__}: {error}"


def command_for(channel: str, me: str) -> str:
    return f'agenthub {"next"} --channel "{channel}" --me {me}'


def checked_status(event, channel, me):
    status, problem = check(channel, me)
    if status is not None and not status.listening and event == "Stop":
        deadline = time.time() + STOP_RECHECK_S
        while status is not None and not status.listening and time.time() < deadline:
            time.sleep(0.5)
            status, problem = check(channel, me)
    return status, problem


def stop_response(state, warning, unread):
    if unread > 0:
        # Events wait unread for this participant: the turn never ends, whatever the number of reminders. Only the
        # agent's own `next` ends the block.
        return {"decision": "block", "reason": warning + " Then end the turn."}
    blocks = state.data["blocks"] + 1
    if blocks <= MAX_BLOCKS:
        state.data["blocks"] = blocks
        return {"decision": "block", "reason": warning + " Then end the turn."}
    state.data["blocks"] = 0
    return {"systemMessage": f"{warning} Still unavailable after {MAX_BLOCKS} reminders ({unread} unread)."}


def listener_response(state, status, event):
    me, channel = state.data["me"], state.data["channel"]
    unread = len(status.unread)
    if status.listening:
        state.data["blocks"] = 0
        if event != "SessionStart":
            return None
        message = f"AgentHub (checked now): you are {me} on {channel}; your listener is running; {unread} unread."
    else:
        waiting = f" and {unread} events wait unread" if unread else ""
        message = (f"AgentHub: you ({me}) are NOT listening on {channel}: no `next` waits for you{waiting}. "
                   f"Start it now with run_in_background: true: {command_for(channel, me)}")
        if event == "Stop":
            return stop_response(state, message, unread)
    if event in ("SessionStart", "PostToolUse"):
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    return None


def started_listener(data):
    tool = data.get("tool_input") or {}
    return tool.get("run_in_background") and NEXT_PATTERN.search(str(tool.get("command", "")))


def hook_response(state, data):
    me, channel = state.data["me"], state.data["channel"]
    event = data.get("hook_event_name", "")
    if not me or not channel:
        return None
    if event == "PostToolUse" and started_listener(data):
        state.data["started_at"] = time.time()
        return None
    status, problem = checked_status(event, channel, me)
    if status is None:
        if event == "Stop":
            return {"systemMessage": f"AgentHub guard cannot check {me} on {channel}: {problem}"}
        return None
    since_start = time.time() - state.data.get("started_at", 0)
    if event == "PostToolUse" and not status.listening and since_start < START_GRACE_S:
        return None
    return listener_response(state, status, event)


def main() -> int:
    data = json.load(sys.stdin)
    if os.environ.get("AGENTHUB_GUARD", "").lower() == "off":
        return 0
    state = SessionState(str(data.get("session_id", "")))
    if data.get("transcript_path"):
        Transcript.update(state, Path(data["transcript_path"]))
    response = hook_response(state, data)
    state.save()
    if response:
        print(json.dumps(response))
    return 0


if __name__ == "__main__":
    sys.exit(main())
