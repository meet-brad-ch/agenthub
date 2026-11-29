"""Claude Code hook: an AgentHub participant cannot stay deaf without being told, and the user is told when it stays deaf.

Register it for three events (see docs/clients.md):
- PostToolUse: after every tool call, when the session's own listener is stale, the agent gets a warning in its context
  with the unread count and the exact command to run.
- Stop: the turn cannot end while the listener is stale. After MAX_BLOCKS consecutive blocks with the listener still
  stale, the stop is allowed (no endless loop) and the USER gets a visible message instead.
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
from pathlib import Path

MAX_BLOCKS = 3
# A real start of the listener: the command (or one part of it after `&&`, `;` or `||`, with optional VAR=value
# prefixes) begins with `agenthub next` or `python -m agenthub next`. A command that only mentions the words (an edit,
# a grep, a document) is not a start.
NEXT_PATTERN = re.compile(r"(?:^|&&|;|\|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
                          r"(?:agenthub(?:\.exe)?|\S*python\S*\s+-m\s+agenthub)\s+next\b")
ME_PATTERN = re.compile(r"--me[\s=]+([A-Za-z][A-Za-z0-9_-]{0,31})")
CHANNEL_PATTERN = re.compile(r"""--channel[\s=]+(?:"([^"]+)"|'([^']+)'|(\S+))""")
STATE_DIR = Path(tempfile.gettempdir()) / "agenthub-guard"


class SessionState:
    """Per session: the participant found so far, how far the transcript was read, and the consecutive Stop blocks."""

    def __init__(self, session_id: str) -> None:
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")
        self.path = STATE_DIR / f"{safe}.json"
        self.data = {"offset": 0, "me": "", "channel": "", "blocks": 0}
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except ValueError:  # A damaged state file: start again from the transcript.
                pass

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
                if b"tool_use" not in raw or b"agenthub" not in raw:
                    yield None, offset
                    continue
                try:
                    entry = json.loads(raw)
                except ValueError:
                    yield None, offset
                    continue
                content = (entry.get("message") or {}).get("content") or []
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in ("Bash", "PowerShell"):
                        tool_input = block.get("input") or {}
                        if tool_input.get("run_in_background"):  # a listener runs in the background (Claude Code)
                            yield str(tool_input.get("command", "")), offset
                yield None, offset

    @staticmethod
    def update(state: SessionState, path: Path) -> None:
        """Read the new part of the transcript; keep the last `agenthub next` participant and channel."""
        if not path.is_file():
            return
        if path.stat().st_size < state.data["offset"]:
            state.data["offset"] = 0  # A new transcript file under the same name.
        for command, offset in Transcript.commands(path, state.data["offset"]):
            state.data["offset"] = offset
            if not command or not NEXT_PATTERN.search(command):
                continue
            me = ME_PATTERN.findall(command)
            if not me:
                continue
            channel = CHANNEL_PATTERN.findall(command)
            channel_text = next(part for part in channel[-1] if part) if channel else os.environ.get("AGENTHUB_CHANNEL", "")
            if channel_text and known_participant(channel_text, me[-1]):
                state.data["me"], state.data["channel"] = me[-1], channel_text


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


def main() -> int:
    data = json.load(sys.stdin)
    if os.environ.get("AGENTHUB_GUARD", "").lower() == "off":
        return 0
    event = data.get("hook_event_name", "")
    state = SessionState(str(data.get("session_id", "")))
    transcript = data.get("transcript_path")
    if transcript:
        Transcript.update(state, Path(transcript))
    me, channel = state.data["me"], state.data["channel"]
    if not me or not channel:
        state.save()
        return 0  # Not an AgentHub participant (or no channel known): no effect.
    status, problem = check(channel, me)
    if status is None:
        # A participant whose listener cannot be checked: never a silent pass; the user sees it (once per turn end).
        state.save()
        if event == "Stop":
            print(json.dumps({"systemMessage": f"AgentHub guard cannot check {me} on {channel}: {problem}"}))
        return 0
    run = command_for(channel, me)
    unread = len(status.unread)
    if status.listening:
        state.data["blocks"] = 0
        state.save()
        if event == "SessionStart":
            context = f"AgentHub (checked now): you are {me} on {channel}; your listener is running; {unread} unread."
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}))
        return 0
    deaf = (f"AgentHub: you ({me}) are NOT listening on {channel}: no `next` waits for you"
            f"{f' and {unread} events wait unread' if unread else ''}. Start it now with run_in_background: true: {run}")
    if event == "PostToolUse":
        state.save()
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": deaf}}))
        return 0
    if event == "SessionStart":
        state.save()
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": deaf + " (checked now; a summary may say otherwise)"}}))
        return 0
    if event == "Stop":
        state.data["blocks"] = int(state.data.get("blocks", 0)) + 1
        state.save()
        if state.data["blocks"] <= MAX_BLOCKS:
            print(json.dumps({"decision": "block", "reason": deaf + " Then end the turn."}))
            return 0
        state.data["blocks"] = 0
        state.save()
        print(json.dumps({"systemMessage": f"AgentHub guard: {me} is NOT listening on {channel} after {MAX_BLOCKS} "
                                           f"reminders ({unread} unread). Messages to {me} are not being received."}))
        return 0
    state.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
