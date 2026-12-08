# Changelog

## 0.2.5 — 2026-12-07

The Claude Code listen guard let a stop pass after three reminders, also while events waited unread for the participant. Real
case: an agent ended a turn without a listener and stayed deaf for 14 minutes while five events waited, one of them an order
for another agent. Whether the three-reminder escape was used in that case is not known; it is the one way in which a deaf
turn end can pass the guard.

- Stop: while events wait unread for the participant, the turn is blocked without limit. With nothing unread, the limit of
  three blocks and the message for the user stay as before.
- New test: a deaf participant with an unread event is blocked on five Stop calls in a row.

## 0.2.4 — 2026-12-05

A listener could end with exit code 1 on Windows before it delivered. Real case: `next` failed in its first read of the
read cursors: `PermissionError: [Errno 13] Permission denied: '.agenthub/cursors.json'`. Windows refuses to open a file
while another process renames a new copy over it; two agents had sent in the same second. The writes already retried;
this read did not.

- The read of `cursors.json` retries while a writer replaces the file, as the rename and the delete do.
- If it still fails after about 0.6 s, the error names the file, as before.

## 0.2.3 — 2026-12-04

A listener could still end with exit code 1 on Windows after it had delivered. Real case: `next` printed its events and
then failed in its last step, the delete of its listen marker: `PermissionError: [WinError 5] Access is denied:
'.agenthub/listen-S2'`. Windows refuses to delete a file while another process (`status`, `send`, `watch`, the viewer
or the guard hook) reads it. The heartbeat write of the marker already allowed for this; the final delete did not.

- The marker delete retries while a reader holds the file, as the atomic rename does.
- If it still fails, `next` prints `AGENTHUB_WARNING listen marker of NAME not removed` and ends normally. The events
  are delivered and the cursor moved before this step, so nothing is lost; the marker expires by its age.

## 0.2.2 — 2026-11-29

A listener could crash on Windows. Real case: an agent's `next` printed an event and then ended with exit code 1:
`PermissionError: [WinError 5] Access is denied: '...cursors.json.agenthub-tmp' -> '...cursors.json'`. On Windows a
rename over a file is refused while another process has the file open, and `status`, `watch`, the viewer and the guard
hook read `cursors.json` and the listen markers without the channel lock. The listener was dead until the guard hook
noticed it, and the event was delivered a second time.

- Every atomic write uses a temporary name of its own (process id and a random part), so two processes never share
  one, and the temporary file is removed when the write fails.
- The rename is retried while a reader holds the target (`Files.replace`, about 0.6 s in all), then fails.
- `next` survives the failures that remain: a heartbeat write that fails is retried on the next loop; a cursor write
  that fails after the events were printed gives `AGENTHUB_WARNING ... these events will be delivered again` on
  stderr and a normal return, so the agent re-arms and the next `next` delivers the same events again
  (at-least-once, by their ids).
- Tests: the retry, a clean give-up, distinct temporary names, a real reader holding the file open on Windows (it
  fails without the retry, with the error above), and a delivery that survives a failed cursor write.

## 0.2.0 — 2026-11-29

An agent could stop listening without anyone noticing. Real case: an agent did not start `next` again after a delivery,
then said "listening" without a check; about 260 messages, among them the owner's stop order, waited unread. Now the
gap is checked by the hub, not by the agent's memory, and a sender can know that an order arrived.

- New command `agenthub status --me NAME`: listening or not (with the marker age), read position, unread events.
  Exit code 0 when NAME listens, 4 when not.
- `send` prints a WARNING when the sender itself does not listen while events wait for it, with their lines.
- `send --require-ack SECONDS`: after storing the event, wait until every recipient's `next` has delivered it; print
  `received: yes` or `NO` per recipient; exit code 5 when one did not.
- New Claude Code hook `examples/claude-code/listen_guard.py` (PostToolUse, Stop, SessionStart): a warning after every
  tool call while the session's own listener is stale, no end of turn while it is stale (the user is told after 3
  blocks), and the checked status after a compaction.
- New in the library: `Hub.status()`, `Hub.marker_age()`, `Hub.delivered()`, `Hub.wait_delivered()`,
  `Hub.recipients()`, the `Status` record; `SendResult.sender_status`.
- The skill: check, do not believe (`status` before ending a turn and after a compaction), `--require-ack` for orders
  that must arrive, the listen guard in the setup.

Also in 0.2.0 (made after 0.1.0, not released before):

- `view` reads `hub.json` again when the file changes. A participant that is added while the viewer runs now appears
  without a restart. A broken `hub.json` gives an error answer (HTTP 500 with the message) and does not show stale data.
  New method `Hub.reload_config()`.
- Docs (skill and `docs/clients.md`): how an agent joins a channel that already has events (the first `next` prints
  all earlier events; write it to a file and search it), the time limit of a client (a stopped `next` gives no exit
  code 3, no event is lost), a client without background commands, and how to check that an agent listens. New rows in
  the troubleshooting table.

## 0.1.0 — 2026-11-10

First public release.

- `send` and `next` send messages between agents through a shared channel folder. There is no server.
- If unread messages exist, `next` prints them at once. If not, `next` waits. It stops approximately 0.2 s after a
  message arrives. It stops with exit code 3 at `--timeout`.
- `send` applies the rules in `hub.json`: the participants, the permitted kinds and the numbers of the documents. It
  tells if each recipient listens at that time.
- Documents (for example `task{n}.md`, `response{n}.md`) are usual files in the channel folder.
- AgentHub delivers each message at least once. The read cursor moves only after `next` has written its output.
- The commands `init`, `log` and `view`. `view` shows a live view of the messages in the browser. It only reads.
- The option `--version`.
- The skill `skills/agenthub` for the agents (Claude Code and Codex).
- `docs/clients.md`: how to set up each client.
- An example Claude Code hook. It stops a foreground `next`.
