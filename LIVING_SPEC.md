# Living Spec — bot-inator

Rolling source-of-truth for the goals, architecture and protocol. Open work
lives in [todo.md](todo.md); finished work, with its full write-up, lives in
[DONE.md](DONE.md). Update this file as decisions land.

## 1. Goals

A local-first macOS agent that builds agent workflows to help the user
wherever it can. It observes system events, reasons about them with an
LLM, and proposes tools and actions that the user approves or rejects
from a MenuBar UI. No background action without consent.

**Standing rules (amendment to "no background action without consent",
user decision 2026-11-10, item #78).** Consent is given per action, on an
approval card, or by a standing rule. A standing rule is the only way a
side-effecting action may run without a card, and only within these
limits:

1. The user creates it. The app may offer a rule only after the user has
   approved the same tool for the same kind of trigger at least 5 times
   with no edits and no denials. A model can never create, change or
   enable a rule.
2. It is narrow: one trigger kind, one tool, one fixed argument pattern.
3. It can never cover: sending or drafting messages or email,
   `generate_custom_tool`, generated tools, `run_shortcut`, deleting
   anything, or any action that uses the network.
4. It runs without a model: matching and arguments are deterministic, so
   text in a file, email or web page cannot trigger or steer it.
5. The user can see and revoke it: every rule is listed in Settings with
   on/off and delete; every automatic run posts a notification with Undo
   and is logged; a rule that is undone twice switches itself off.

Everything outside these limits still needs an approval card.

Built (#78, wave 16; `ai/standing_rules.py`, `routes/rules.py`, Settings >
Standing rules). The narrower choices it made, part of the limits: only
`move_file`, `create_reminder`, `create_event` and `create_note` (the
built-ins History can undo) may have a rule; triggers are `file` and
`mail_received` only, a mail rule matches the sender header only (never
words in the email, mailing lists left out); the only placeholders are
`{path}` (exactly `move_file`'s `src`) and `{date}`; a move rule keeps the
file's name and files only into ordinary home folders (no dot folders,
`~/Library`, `~/.ssh`, `~/.bot-inator`). An offer is raised only from a card
whose arguments came from structured data (the triggering file's path, a
one-action prepared offer, a watch's own spec), is listed in Settings and
announced by an "Always do this?" notice; a rule exists only after the
user's accept route re-checks every limit and the clean-approval count. At
most 20 rules, 20 runs per rule a day, one run per file / message. The run
hook sits in `Orchestrator._handle_event` after #84 recording and #87
delivery (a paused, held or capped event never reaches a rule) and before
any turn: deterministic match, fixed arguments, the built-in function
itself, journaled (#83, `source="rule"`), then a thought, a "Done
automatically" notice with one-click Undo and a macOS notification. A run
whose tool failed is not journaled and the normal card path goes on.
Store `~/.bot-inator/standing_rules.json` (0600, `AGENT_STANDING_RULES_PATH`).

**Screen watching (amendment to #107 decision 1, user decision
2026-11-21, item #147).** The daemon may capture the front window without a
card only while the Settings switch `AGENT_SCREEN_WATCH` is on (default off)
AND a session the user started (15 min, 1 h or 4 h; menu bar or Settings) is
running. Sessions live in memory: a restart ends them. Captures are reads:
each one passes `look_at_screen.resolve("front_window")` (secure input,
never-watch apps, private windows, sensitive sites, bot-inator's own
windows) and `vision_engine.route()` (cloud vision needs the personal-text
opt-in, 7c), is described once by the vision model and deleted. The
description becomes a signal-only `screen_seen` event: the tool-calling
agent never runs on it; only open-help's generate → judge → feedback
filter (7d) can turn it into an idea card, and 7a's card rule is unchanged.
`description`/`title` are personal text (placeholder for cloud engines
without the opt-in) and outside text for taint (#81). The menu bar icon is
an eye while a session runs. `events/screen_watcher.py`,
`routes/screen_watch.py`, `ScreenWatchSettingsView.swift`.

**Always allow and the countdown (amendment to 7a, user decisions
2026-11-18, items #115–#117).** Asked "can we add a button that always
allows something to happen ... I want the model to have more freedom but
also want to balance that with the users trust". Two more ways to consent,
both limited to the tools History can undo (`move_file`, `create_event`,
`create_reminder`, `create_note`):

1. **Always allow** (#116): a button on such a card. Clicking it approves
   the card and lets that tool run without a card on the same trigger kind
   from then on. The model still picks the arguments (this is what sets it
   apart from a standing rule). Every run is journaled, posts a banner with
   one-click Undo and a macOS notification; Settings → Always allowed lists
   and removes each entry; two undos switch it off. A model can never add
   one: only the user's click on a card that offered it.
2. **Countdown** (#117): such a card approves itself after 10 s unless the
   user denies or touches it. Only while the user used the Mac in the last
   2 minutes (nobody there → it waits for a click), never for a turn from
   the phone.

Also (#115): suggestions from a burst of email reach the user as one card
with a tick box each, not one card per email. Everything else still needs
a card.

**Nothing is deleted for good (constraint on 7b, user decision
2026-11-18, option B, items #122–#123).** Generated tools may "delete" only
by moving to the Trash:

1. **Files** go to `~/.Trash` through `tools.tool_sandbox.move_to_trash`.
   The sandbox denies every unlink under `$HOME` outside the tool's own
   folders (on macOS that also covers the source of a rename), so moves go
   through a daemon relay that checks each path. Replacing an existing file
   under `$HOME` is refused.
2. **Mail** goes to Mail's Trash mailbox. **Reminders and events** have no
   Trash: ideas to delete them, empty the Trash, or delete permanently are
   refused before any card.
3. The draft check rejects unlink-type calls and `rm`; the dry run enforces
   the same profile (#114 parity). The call card says "Moves N items to the
   Trash".
4. In a turn that read outside text (#81), `run_shortcut` is refused before
   any card unless the user typed the Shortcut's name in Chat, and a tool
   idea that quotes 5+ words of that text is refused (#122).

**Personal model (constraint on 7a and 7c, user decision 2026-11-18,
items #118–#121).** Asked "the app offers to start training a local model
for you"; approved with "Start wave 22". A user's own LoRA adapter may
decide what to offer and write the card, and nothing else:

1. **It never touches consent.** Approval cards, Always allow, the
   countdown, standing rules and the phone codes stay deterministic code.
   No adapter output can approve, skip or shorten a card, and the gate
   runs the same whichever model is loaded.
2. **Its data stays local and opt-in.** The training corpus
   (`~/.bot-inator/training.db`, 0600) is off by default; email and
   message text need a second toggle. Training, held-out and comparison
   rows never leave the Mac and are deleted with the opt-out.
3. **It is used only if it measurably wins** (#121 gate: personal,
   regression and safety suites; no safety case the base model passes may
   newly fail) and the user can return
   to the base model in one click.

**Knowledge index (constraint on 7a and 7c, user decisions 2026-11-19,
item #134).** Chat may search a local index of the user's own data to
answer questions. It is retrieval only; indexed content is not training
data for the personal model.

1. **Sources are opt-in, one at a time.** Mail, chosen folders, past Chat
   turns and meeting notes, each off by default. Mail has its own toggle.
   iMessages were not a v1 source.
   AMENDED (user, 2026-11-20, items #137–#141): iMessages (with an exclude
   list), Calendar, Notes, browser history and imported AI-chat exports may
   be added as sources, each off by default with its own toggle and under
   every rule in this section. Browser page text is a second, separate
   opt-in because it uses the network; each fetch is in the privacy ledger.
2. **The index stays on the Mac.** Snippets go to a cloud model only when
   that source's cloud toggle is on, and every such send is in the privacy
   ledger (#82).
3. **Retrieved text is outside text.** A turn that used it is tainted as
   in #81/#122: `run_shortcut` is refused and tool ideas may not quote it.
   It never approves, skips or shortens a card.
4. **Off means gone.** Turning a source off deletes its rows; "Forget
   everything" deletes the whole index.

**Card chat (#130).** The tool-idea and code-review cards carry a small
chat thread in place of the note field. Nothing typed there is consent:
only the card's Approve and Deny buttons decide, the chat model has no
tools, and Approve is refused while a reply is in flight. A plan changed in
chat is shown on the idea card before Approve builds it, and is checked
like a fresh idea (#122 quotes, #123 deletes). Code changed from chat
always re-enters the code gate: the old card is resolved as not approved
and can install nothing, and the new draft goes through the checks, the
sandboxed dry run and the critic onto a fresh code-review card (7b). The
thread lives in memory only and is dropped when the card closes; it uses
the daemon's existing engines under the existing privacy and ledger rules.

**Stop (#143).** Stopping a chat turn never approves anything: a card the
turn opened is withdrawn (resolved as not approved, closed in the app and its
phone code killed) and nothing on it runs; no further tool call or model
output of the turn can act. A call already approved and running is allowed to
finish, and the stopped reply says that it completed.

**iPhone remote (amendment to 7a and 7c, user decisions 2026-11-10, item
#85).** 7a: a reply `yes <code>` / `no <code>` sent from the user's own
devices (`is_from_me = 1`, iMessage service, in the own thread only) is
consent for the one card carrying that code. Codes are single use and end
with the request. Code review, `generate_custom_tool`, `run_shortcut`, cards
with origin notes (#81) and cards with several actions are never approvable
from the phone. The app's texts to the own thread are chat-channel output,
not a tool call: `send_imessage` stays unregistered and the model never
picks a recipient. 7c: answer and card text may travel through Apple's
iMessage to the user's own handle only while the remote is on
(`AGENT_REMOTE`, off by default); every message is recorded in the privacy
ledger (kind `imessage`), at most 20 an hour. A card is mirrored only while
the Mac is idle (`AGENT_REMOTE_IDLE_MINUTES`, default 10) or when the turn
came from the phone, and then waits up to 15 minutes; the phone's answer
resolves the same future the Mac card waits on, and an `approval_resolved`
frame closes the Mac card.

**foreman-inator (#154).** Off by default (`AGENT_FOREMAN`, 7c).
[foreman-inator](https://github.com/Bforsyth1234/foreman-inator) turns a
GitHub issue labeled `agent` into a pull request; bot-inator is an optional
client that talks only to GitHub, never to the worker.

1. **As the user.** Every call goes through the user's own `gh` login, only for
   the repositories listed in Settings, and is a ledger row (kind `github`). No
   token is stored. Labels, reviews and comments are made as the user, because
   foreman-inator ignores an `agent` label anyone else added; the card says so.
2. **A card each time.** Opening an issue, reviewing a pull request and
   commenting each need their own card: never a standing rule, Always allow, the
   countdown, a bundle or a generated tool (trusted ones included).
3. **It never merges.** There is no merge call. Approving a pull request that
   has auto-merge on would merge it, so that is refused and left to GitHub.
4. **The watcher's cards have no model in the loop.** A pull request that is
   ready, or a question on an issue, becomes one card built by code
   (`ai/foreman_cards.py`), so it has no origin notes. The events reach no idea
   source either. An edit on the card changes the decision and the comment only.
   When the item is merged, closed, answered or gets a newer commit, its card is
   withdrawn (as for Stop) and nothing on it runs. A model that calls these tools
   in a turn goes through the normal gate, with origin notes if it read outside
   text (`foreman_status` counts as such).
5. **From the phone** (part of the iPhone remote's consent rule above, and only
   for a `review_pull_request` card): `changes <code> <comment>` approves that
   card with the decision "request changes" and that comment. `yes <code>`
   approves the pull request; when auto-merge is on, a bare `yes` is refused. A question's
   card is not mirrored, since a `yes` would post nothing.

**Watch me (#84).** A recording is explicit (menu item or ⌃⌥⌘R) and stops
by itself after 5 minutes. While it runs it takes events first, before #87
delivery and any rule: step events are recorded (memory only, never the
activity history), chat passes through, everything else is deferred and
released when it stops. The reviewed trace + one sentence become a spec
(`pattern_detected`, source `demonstration`) that goes through the normal
idea card, code review (7b) and sandbox; nothing is replayed. Refused when
the main or drafting engine is a cloud one without the personal-text opt-in.

**Meeting notes (#86).** Off by default (`AGENT_MEETING_NOTES`). The daemon
only OFFERS ("Take notes for <title>?"); the app records only after the
user's click. Audio stays in `~/.bot-inator/meetings/audio/` and is deleted
once a transcript exists and on every failure; the transcript (0600) never
goes to a cloud engine, whatever the provider or the personal-text opt-in
(the summary uses local engines or local rules only). The result is ONE
prepared-offer card (reminders, a follow-up event, an unsent draft, a note);
nothing runs before it is approved.

**Undo is a user click, not a bypass (#83).** History (`ai/action_journal.py`)
records every side-effecting call that ran after its card (and each action of
an approved prepared offer). Undo reverses `move_file`, `create_event`,
`create_reminder` and `create_note` only after checking the item is unchanged
since ("Changed since, not undone" otherwise); it is the user's click, with
no card, and never runs a tool the model chose.

**The injection shield (#81).** Text the agent reads (an email, a web page,
a file, an iMessage, an invite, an MCP result, quick-ask's selected or
clipboard text) can hold instructions. `ai/taint.py` marks a turn,
deterministically and with no model, when its event carries outside text
(`mail_received`, `imessage_received`, a `pattern_detected` idea built from
one: `mail_*`, `tracking_number`, `plan_with_time`, `lookahead_*`,
`meeting_with_video_link`, or an idea whose `source_event_type` is mail /
iMessage / calendar) or when a tool that returns outside text ran in it
(`read_email`, `read_active_tab_text`, `summarize_file`, `read_clipboard`,
`list_events`, `read_front_window`, any MCP tool). In a marked turn a
read-only tool that writes state (`remember_preference`, an MCP tool the
user marked "runs without asking") loses its bypass and raises a card. The
shield can only ADD a card, never remove one. Skyfall's tools (#155)
follow the same rules: one card per step, on top of Skyfall's own questions.
Their cards say what the control is, in words read from the screen; an id the
window describes in two ways is shown as unclear. Every card in a marked turn
carries `origin_notes`: what was read, and for each target argument (`to`,
`path`, `url`, `preference`, ...) whether it came "from you", "from the
email, not from you", or was written by the assistant. The text kept for
matching is a bounded in-memory copy, dropped at the next turn.

**Never-watch apps (#87).** Nothing observes an app on the never-watch list
(`ai.delivery.is_never_watched`; password managers by default, editable in
Settings > Delivery): no `app_activated` event, no `clipboard_changed`
event, `read_active_tab_text` refuses it, and #89's `read_front_window`
sends the same list to the app, which refuses those apps before reading.

**Guiding question.** For every event, or window of events, the LLM asks:
*"How could I possibly help the user here?"* That question is always
asked. It is never gated on repetition or on a fixed list of event kinds.

**Ask always, surface rarely.** Open-ended generation from a small model
over-proposes (Phase 5.2: "add a screenshot to the calendar"). So the
pipeline has two separate stages:

1. **Generate.** Ask the guiding question freely and produce candidate
   ideas. Generating is cheap and its output is never shown directly.
2. **Filter.** A candidate reaches the user only if it passes a quality
   bar: critic review, static draft checks and a dry run
   (`tools/draft_critic.py`, `tools/draft_checks.py`,
   `tools/draft_dry_run.py`). When in doubt, drop it.
3. **Learn.** Approvals and rejections tune what passes the bar, so
   suggestions fit this user over time.

Known-good follow-ups (`FOLLOW_UPS` in `ai/idea_sources.py`) and the
repeated-workflow detector (`ai/pattern_recognizer.py`) are seed sources
of high-confidence ideas. They are not the only ideas allowed.

Inference runs on-device (MLX) by default. Cloud inference is an opt-in
alternative: any OpenAI-compatible preset (#97: Groq, OpenAI, Anthropic,
Gemini, xAI, OpenRouter, custom), first Groq (`AGENT_PROVIDER=groq`, Phase
4.7). Whether an engine is cloud is decided by its base URL's host, not the
provider name: a loopback URL (Ollama, LM Studio: the `local_server`
preset) is local, and its calls are not ledger rows. With a cloud provider selected,
event summaries, chat and tool drafts leave the machine; nothing else
about the consent model changes.

**First run (#93).** A fresh install (no `~/.bot-inator/settings.json`)
starts with no engine loaded and downloads nothing; the app shows the
first-run screen (`FirstRunView.swift`, `routes/first_run.py`,
`ai/first_run.py`). It marks Local (24 GB of memory and up) or Cloud key
(under 24 GB) "Recommended for this Mac" but selects nothing: the user
picks Local, Cloud key or Mixed (only tool drafts to the cloud), and a
cloud engine needs their own key. The stock local models download only
from the screen's Download button. An install with a settings file never
sees the screen, and its routes refuse (409) once it is answered.
`AGENT_SKIP_FIRST_RUN=1` turns it off (tests, scripted setups).

**The egress ledger (#82).** Everything that leaves the Mac is recorded in
`~/.bot-inator/egress.db` (`ai/egress_log.py`, override `AGENT_EGRESS_DB`,
0600, 90 days): one row per cloud completion (`GroqEngine._chat_completion`
and the agent loop's Groq client: host, role, model, bytes, tokens, whether
personal text was sent or replaced), per MCP tool call, per network-enabled
sandboxed tool run, per `open_url` (host only), and per model download
(Hugging Face cache growth on an MLX or sentence-transformers load). What
was sent is kept only with `AGENT_EGRESS_KEEP_TEXT=1` (7 days). A guard test
(`tests/test_egress_log.py`) fails when a daemon file imports a network
module without a ledger hook. Settings > Privacy ledger lists it; the menu
and Debug show today's one-line summary ("Nothing left this Mac today").
`clear_memory` empties it.

## 2. Topology

```
┌──────────── MenuBarUI.app (SwiftUI + AppKit) ────────────┐
│  AppDelegate → WebSocketManager → {ThoughtStreamView,    │
│                                    DebugView,            │
│                                    ApprovalPresenter}    │
└──────────────────────────┬───────────────────────────────┘
                           │ ws://127.0.0.1:8000/ws/stream
┌──────────────────────────▼───────────────────────────────┐
│  agent-daemon (FastAPI, uvicorn on 127.0.0.1:8000)       │
│                                                          │
│  EventBus ◄── MacAppListener ──► _mac_app_helper (child) │
│          ◄── FileWatcher     (watchdog)                  │
│          ◄── IMessageWatcher (sqlite ro poll of chat.db) │
│     │                                                    │
│     ▼                                                    │
│  Orchestrator ── smolagents adapter ── engine triplet    │
│        │          (_MLXModel |         (main, analysis,  │
│        │           OpenAIServerModel)   drafting)        │
│        └─ approval-gated tools                │          │
│        └─ subscribers (WebSocket fan-out)     │          │
│        └─ idea sources → pattern_detected     ▼          │
│                              AGENT_PROVIDER=local: mlx-lm│
│                              AGENT_PROVIDER=groq:  Groq  │
└──────────────────────────────────────────────────────────┘
```

`_mac_app_helper` is a dedicated Python child process whose main thread
runs ``NSRunLoop``; it observes
``NSWorkspaceDidActivateApplicationNotification`` and emits one JSON line
per activation on stdout. The daemon never touches ``NSWorkspace`` in-process
because uvicorn owns its main thread — see §4 for the rationale.

## 3. Daemon protocol

The daemon speaks two transports on `127.0.0.1:8000`: a persistent
WebSocket (real-time event stream + approvals, §3.1) and a small
read/write HTTP surface for operations that do not fit a broadcast
model — tool management today, diagnostics later (§3.2).

**Auth (#27).** Every HTTP request and WS handshake passes two checks, in
this order (`agent-daemon/auth.py`, pure ASGI middleware):
1. *Origin.* Any request carrying an `Origin` header is refused (HTTP 403;
   WS handshake closed with 1008, HTTP 403 on the wire), unless the origin
   is listed exactly in `AGENT_ALLOWED_ORIGINS` (comma separated, empty by
   default, no wildcard). Browsers always send `Origin` on cross-site
   requests and WebSockets; URLSession, curl and `websockets` send none.
   This also applies to `GET /health`.
2. *Token.* `Authorization: Bearer <token>` with the per-install secret in
   `~/.bot-inator/token` (`secrets.token_urlsafe(32)`, file 0600, dir 0700,
   created at daemon start if missing, `AGENT_TOKEN_PATH` overrides; never
   logged). Compared with `hmac.compare_digest`. Missing/wrong → 401 with
   `WWW-Authenticate: Bearer`; on the WS, close 1008 before accept. Only
   `GET /health` is exempt. The Swift clients (`DaemonAuth.swift`) re-read
   the file on every connect/request and send it as a header, including on
   the `URLSessionWebSocketTask` handshake (built from a `URLRequest`).
   `/api/restart` re-execs with the same token file, so clients keep
   working.

### 3.1 WebSocket protocol

Endpoint: `ws://127.0.0.1:8000/ws/stream`. Every frame is a single JSON object
validated by `schemas/ws_messages.py::WSMessage` (discriminated on `type`).

Server → client: `status`, `thought`, `approval_request`,
`code_approval_request`, `tool_result`, `error`.
Client → server: `approval_response`, `code_approval_response`,
`command` (`pause_listeners`, `resume_listeners`, `reload_model`,
`clear_memory`, `reload_dynamic_tools`, `chat_cancel` (#143, with
`message_id`)).
Wave 15 fields (all optional, absent from older daemons):
`approval_request.origin_notes` `[str]` (#81) and `reversible` (#83);
`code_approval_request.previous_code` (#90: a repair's diff base);
`approval_request.chat` / `code_approval_request.chat` (#130: the card has
a chat thread, `POST /api/card-chat/{request_id}`, instead of the note
field) and `code_approval_request.replaces_request_id` (#130: this code was
rewritten from that card's chat; the older card can no longer be approved;
a rewrite that ends without a new card closes the old one with
`approval_resolved` outcome `declined`);
`command.duration` `"1h" | "tomorrow" | "indefinite"` (#87, for
`pause_listeners`); `status.paused`, `paused_until` (ISO or "indefinite"),
`held_count`, `inbox_count` (#87; a status frame is broadcast whenever they
change). `pause_listeners` is a real Pause: listeners keep running, the
delivery gate holds agent work and drops the rest; `resume_listeners`
resumes with no restart.
Calendar (#60): server → client `calendar_request`; client → server
`calendar_response`, `calendar_status` (see the Calendar flow below).
Wave 16 frames:
- **`approval_resolved`** (server → client, #85) `{request_id, outcome:
  approved | declined | timed_out | withdrawn, note?}`: sent for every card once it is
  answered (from any window or the phone) or times out; a client still
  showing that card closes it without answering. `withdrawn` (#143): the
  chat turn that opened it was stopped; also sent for a code-review card, and
  for a foreman-inator card whose item no longer waits (#154; `note` says which).
- `notice.action` may be `{kind: "undo", entry_id}` (#78): the "Done
  automatically" notice of a standing-rule run; the banner's Undo calls
  `POST /api/rules/runs/{entry_id}/undo`. `open_settings` keeps
  `{kind, url}`.
- **`demonstration_trace`** (server → client, #84) `{recording_id?, state:
  idle | recording | stopped | drafted | refused, started_at?, ends_at?,
  stop_reason?, steps: [{id, kind, text}], reason?, tool_name?,
  deferred_count?}`; **`demonstration_draft`** (client → server)
  `{sentence ≤ 2000, removed_step_ids}`; `command` actions
  `demonstration_start` / `demonstration_stop` / `demonstration_cancel`.
- Meeting notes (#86): server → client **`meeting_record_offer`**
  `{meeting_id, title, start, end, stop_at, engine: apple | whisper,
  attendee_count}` (an offer, never a start) and **`meeting_record_stop`**
  `{meeting_id, reason}`; client → server **`meeting_record_state`**
  `{meeting_id?, state: idle | started | stopped | failed | declined, title?,
  stop_at?, microphone, speech_recognition, error?}` (authorization names
  `not_determined | restricted | denied | authorized`; they feed the
  Permissions rows) and **`meeting_audio_ready`** `{meeting_id, title?,
  started_at?, ended_at?, audio_path?, system_audio_path?, transcript_path?,
  error?, stop_reason?}` (processed in a task; anything but a card is told
  as a notification).
- Contacts (#127): server → client **`contacts_request`** `{request_id,
  op: find | request_access, name, limit, timeout_seconds}` to one
  connection; client → server **`contacts_response`** `{request_id, ok,
  contacts?: [{name, emails, phones, organization}], truncated, error?,
  authorization?}` and **`contacts_status`** `{authorization}` (on connect,
  on change, every 30 s). The app fetches only those four fields; the
  daemon's parser drops anything else. There is no list-all op.
- Front window (#89): server → client **`screen_text_request`**
  `{request_id, max_chars, never_watch, timeout_seconds}` to ONE connection
  (the one that last sent `screen_text_status`); client → server
  **`screen_text_response`** `{request_id, ok, app?, bundle_id?, title?,
  text?, truncated, error?, error_code?, accessibility_trusted?}` and
  **`screen_text_status`** `{accessibility_trusted}` (on connect and on
  change). `user_message.context.selection_source` may be `"window"` (no
  text sent; the daemon reads the window itself).
Chat: client → server `user_message` `{message_id, text, context?}`.
`context` (#74, quick-ask panel only; absent from the Chat window and older
clients) is `{front_app?, window_title?, selection?, selection_source?
"selection" | "clipboard"}`. `ai/chat_context.py` appends it to that one
turn's prompt; it is never stored (not in `memory.log_chat`, not in the
recall query), and under a cloud main engine without the personal-text
opt-in the selection is replaced by a "kept on this Mac" line (7c).
Stop (#143): client → server `command` `{action: "chat_cancel", message_id}`.
The daemon runs each chat turn as its own task keyed by `message_id` (turns
stay one at a time); `chat_cancel` stops it: open cards get
`approval_resolved` `withdrawn`, a call already approved and running
finishes, then a `complete` thought and the assistant `chat_log` row carry
the stopped reply (it starts with "Stopped."; the knowledge index keeps that
turn's question only). An unknown or finished id is a no-op; an id still
queued ends as stopped when it comes up. The Chat window's send button is
Stop while a turn is pending (Esc too), and so is Quick Ask's.

Thought stages: `event_received` → `analysis` (optional) → `memory`
(optional) → `reasoning` → `plan` → `tool_result` → `complete`. The
`analysis` stage carries the `MLXEngine.evaluate_event` summary and is
skipped when that returns an empty string. The `memory` stage carries
the pipe-joined text of the top-k recalled prior memories and is
skipped when recall returns nothing.

Approval flow:

1. Orchestrator wraps each registered tool in `_wrap_tool_for_approval`.
2. On invocation, it emits `approval_request` with a fresh `request_id`
   and a `tool_args` payload shaped like `{"args": [...], "kwargs": {...}}`,
   fans out to every subscriber, and awaits the matching response.
3. `approval_response` may optionally include an `edited_args` field with
   the same shape as `tool_args`. When present, the orchestrator calls
   the tool with the edited values instead of the agent's proposal
   (see `Orchestrator._apply_edits`).
4. Default timeout: 120 s. On timeout or `approved: false`, the wrapper
   returns `{"skipped": True, "reason": "user_denied"}` back into the
   agent loop which surfaces a `no action` thought.
5. Prepared offers (#76): `approval_request` may carry `actions`
   (`[{tool, args, enabled, label}]`, `ApprovalAction`; absent = a one-call
   card). Two or more actions: `tool_name` is `prepared_offer` and the card
   shows a tick box per action; the response's `edited_args` carries
   `{"actions": [...]}` back (or plain `{"args","kwargs"}` edits for a
   one-action card). The bundle card IS the approval: only the ticked
   actions run, after Approve, through the normal tool functions, and only
   tools the offer listed (`prepared_offers.BUNDLE_TOOLS`: `move_file`,
   `create_reminder`, `create_event`, and for #88 watches `draft_email`,
   `create_note`, `open_app`, `open_url`, `run_shortcut`).
   Deny or timeout runs nothing. The #79 offer and decision records happen
   as for any card.
6. Learned preferences (#72): a call whose tool + trigger kind the user
   denied 3 times in a row (no approval between) is refused before its card
   with `user_declined_before`; a `pattern_detected` idea for it is not
   offered. A preference never lets a call run without its card (7a).
7. Injection shield (#81, §1): in a marked turn `remember_preference` and
   user-marked MCP tools raise a card, and every card carries
   `origin_notes`, shown first on the card in orange ("Shaped by text it
   read"). A prepared offer built from outside text carries them too.
8. History (#83): every call that ran after its card is journaled
   (`ai/action_journal.py`). `reversible` is true for an undoable tool's
   one-call card (not a bundle, not a card with `origin_notes`); the app
   shows it as a small panel that keeps the front app's focus.
9. Right-moment delivery (#87): `Orchestrator._handle_event` asks
   `ai.delivery.Delivery.decide` before anything else (no thought, no
   observer, no model call, no activity row while paused). Agent-initiated
   events (`pattern_detected`, `mail_received`, `imessage_received`, `file`,
   and #154's `foreman_pr_ready` / `foreman_needs_info`, which are never capped,
   do not count toward the cap and keep for 7 days) are held during a timed
   calendar event, screen sharing, typing (key in the last 3 s) or Pause, and released one at a time when free; a held offer
   expires after its shelf life (recorded as `expired` in #79, never
   `timed_out`). Past the daily cap (default 8 cards) an idea goes to the
   Inbox instead of a window. The cap is an idea limit: ambient cards (mail,
   messages, files) count toward it but are never held by it, so the count
   can pass the cap, and the UI labels it "ideas wait after N", never
   "N of N". Chat and quick-ask always run.
10. Watches (#88): a watch idea (source `watch`, trigger `watch:<id>`)
   carries a one-action prepared offer with its exact arguments, so the card
   is filled in and no model runs. Every watch action still needs its card.
   One exception to "a watch raises a card" (#125): on a `time` trigger only,
   the action may be `ask` (`{"question": "..."}`, literal text, `{date}`
   only, ≤ 300 chars). A due `ask` watch publishes a `scheduled_ask` event,
   never an idea. The orchestrator answers it in a background turn
   (`_turn_kind = "scheduled"`) through the normal approval gate: read-only
   tools run, any other tool raises its card, `read_front_window` refuses,
   the web tools ask first (#124), and `generate_custom_tool` /
   `repair_generated_tool` are refused before any card. The answer is one
   thought plus one notification. Delivery holds it like an offer
   (`AGENT_INITIATED`). Its backtest lists the next three run times.

Calendar flow (#60): the menu bar app owns EventKit (the daemon's Python
is silently denied it), and the daemon asks it over this WebSocket.

1. On connect (after the hello `status`) and whenever it changes (checked
   every 30 s and after each request), the app sends
   **`calendar_status`** `{authorization}` (EKAuthorizationStatus name:
   `not_determined | restricted | denied | full_access | write_only`, read
   without prompting). Only a connection that sent it can serve Calendar.
2. `tools/calendar_access.py::AppCalendarBridge` sends
   **`calendar_request`** `{request_id, op: list | create | request_access,
   args, timeout_seconds}` to ONE connection (the one that most recently
   sent `calendar_status`), from the calling worker thread via
   `run_coroutine_threadsafe`, and blocks on a future keyed by `request_id`.
   Timeout 15 s; 120 s while the status is `not_determined` (the first
   request shows the macOS prompt) and for `request_access`.
3. The app answers **`calendar_response`** `{request_id, ok, events? |
   event_id? + calendar?, error?, authorization?}`; `main.py` routes it to
   the bridge. Events are #42 dicts, plus optional `attendees`
   `[{name, email, is_self}]` (#80; the key is absent when the backend
   doesn't know, `[]` for no other people). A disconnect fails pending requests.
4. `ready()` (watcher / setup-scan gate) = the reported status is
   `full_access`; the Permissions `calendars` row reads the same status,
   and its Request click sends `request_access`. No app connected → the
   tools answer "open the bot-inator menu bar app to use Calendar".

Code-approval flow (Phase 4 meta-tool generation):

1. `PatternRecognizer` spots a repeating workflow, emits a synthetic
   `pattern_detected` event back onto the bus.
2. Orchestrator handles the `pattern_detected` event by emitting a
   normal `approval_request` for a synthetic `generate_custom_tool`
   invocation (`tool_args = {"kwargs": {"tool_name", "description",
   "expected_logic"}}`). The user approves/denies the *idea* first.
3. On approval, the orchestrator drafts the Python module body on the
   main engine, runs the static sanity checks (see DONE.md #6), and
   emits a **`code_approval_request`** frame:
   `{request_id, tool_name, description, code, timeout_seconds}`.
4. The MenuBar UI surfaces the code in `CodeReviewAlert` and replies
   with a **`code_approval_response`**:
   `{request_id, approved, edited_code?, user_note?}`. `edited_code`
   lets the user tweak the script before it is installed.
5. On `approved: true`, the meta-tool writes
   `agent-daemon/tools/generated/<tool_name>.py` (via tempfile +
   `os.replace`), then invokes `Orchestrator.load_dynamic_tools()` to
   hot-load it. Denial or timeout: the draft is discarded and a
   `tool_result` thought records the decision.

### 3.2 HTTP API

Non-streaming, request/response operations live on plain HTTP so they
can be driven by ordinary `URLSession` calls from the MenuBar app and
by `curl` during debugging. All responses are JSON; all routes are
local-only (the daemon binds `127.0.0.1`) and, except `GET /health`, need
the bearer token (see Auth above):
`curl -H "Authorization: Bearer $(cat ~/.bot-inator/token)" http://127.0.0.1:8000/api/tools`.

| Method | Path                      | Purpose                                          |
|--------|---------------------------|--------------------------------------------------|
| GET    | `/health`                 | Liveness probe: `{"status":"ok","version":...}`. |
| GET    | `/api/tools`              | List of every tool the agent knows about.        |
| DELETE | `/api/tools/{tool_name}`  | Uninstall an agent-authored tool.                |
| GET    | `/api/outcomes/stats`     | Per-source / per-kind approval + kept rates, each source's adjustment, card-decision summary (#79). |
| GET    | `/api/outcomes/removal-candidates` | Tools approved ≥ 30 days ago, never run since (#79). |
| POST   | `/api/outcomes/removal-candidates/{name}/keep` | Stop listing one (#79).      |
| GET    | `/api/activity`           | Activity-history stats, switch, current routine candidates (#75). |
| PUT    | `/api/activity`           | `{enabled}`: the history switch (#75).            |
| DELETE | `/api/activity`           | Forget every activity row (#75).                  |
| GET/PUT| `/api/meeting-prep`       | `{enabled, minutes_before 1..10, locked_fields}` (#71). |
| GET    | `/api/preferences/learned` | Preferences learned from card decisions, newest first: `[{id, text, rule, tool_name, trigger_kind, created_at}]` (#72). |
| DELETE | `/api/preferences/learned/{id}` | Forget one (tombstoned: old decisions don't re-learn it) (#72). |
| GET    | `/api/mcp/servers`        | MCP servers, their tools and flags, the load cap (#69). |
| POST   | `/api/mcp/servers`        | Add `{name, command, args, env}` (stdio only) (#69). |
| DELETE | `/api/mcp/servers/{name}` | Stop and forget a server (#69).                   |
| POST   | `/api/mcp/servers/{name}/restart` | Restart a server (#69).                   |
| PATCH  | `/api/mcp/servers/{name}/tools/{tool}` | `{enabled?, runs_without_asking?}` (#69). |
| GET    | `/api/actions`            | History: journaled actions, newest first, with what can still be undone (#83). |
| POST   | `/api/actions/{id}/undo`  | Undo one (the user's click; refused when the item changed since) (#83). |
| GET    | `/api/egress`             | Privacy ledger rows + today's totals + `keep_text` (#82). |
| GET    | `/api/egress/stats`       | One day's totals (`day=YYYY-MM-DD`) (#82).         |
| PUT    | `/api/egress`             | `{keep_text}`; off also erases kept text (#82).   |
| DELETE | `/api/egress`             | Forget every ledger row (#82).                    |
| GET    | `/api/delivery`           | Pause, held offers, Inbox, cards today, busy checks, `debug_line` (#87). |
| POST   | `/api/delivery/pause`     | `{duration}` (`1h`, `tomorrow` or `indefinite`) or `{minutes}` (#87). |
| POST   | `/api/delivery/resume`    | End Pause (#87).                                  |
| GET    | `/api/delivery/inbox`     | Offers over today's cap (#87).                    |
| POST   | `/api/delivery/inbox/{id}/open` | Show it now (user-caused: no cap, no hold) (#87). |
| DELETE | `/api/delivery/inbox/{id}` | Dismiss it (#87).                                |
| POST   | `/api/delivery/held/{id}/open` | Show a held offer now (user-caused: not held again, not counted toward the cap) (#131). |
| DELETE | `/api/delivery/held/{id}` | Dismiss one held offer (#131).                   |
| DELETE | `/api/delivery/held`      | Clear every held offer: `{cleared}` (#131).       |
| GET/PUT| `/api/delivery/settings`  | `{daily_cap, never_watch}` (#87).                 |
| GET    | `/api/knowledge`          | Knowledge index status: per source `{enabled, cloud, items, chunks, last_indexed, error}`, folders, running, vector (#134). |
| PUT    | `/api/knowledge/sources/{source}` | `{enabled?, cloud?}`; off deletes the source's rows and its cloud toggle (#134). |
| GET/PUT| `/api/knowledge/folders`  | `{folders}`; a removed folder loses its rows (#134). |
| POST   | `/api/knowledge/index-now` | Start a pass now (409 while one runs) (#134).    |
| POST   | `/api/knowledge/forget`   | "Forget everything": deletes the index, every source off (#134); options back to defaults except the keep-out lists (Messages exclude, excluded sites, browser profiles, Notes folders) (#137–#141). |
| GET/PUT| `/api/knowledge/sources/{source}/options` | Per-source options of `imessages`, `calendar`, `apple_notes`, `browser_history`, `ai_chats`; PUT validates (400 with the reader's message) and deletes newly narrowed rows at once (`deleted`); a change only a re-read can prune starts a one-source pass in a worker thread (#137–#141). |
| GET    | `/api/knowledge/sources/{source}/choices` | The reader's pickers (Messages conversations + Full Disk Access error, Notes folders, browser profiles + look-back choices + suggested sites, AI-chat imports), in a worker thread; 404 for Calendar (#137–#141). |
| POST   | `/api/knowledge/sources/ai_chats/imports` | `{path}` (absolute): ChatGPT / Claude export read once in place; same path again replaces the entry, keeping its id; 400 for a bad file (#141). |
| DELETE | `/api/knowledge/sources/ai_chats/imports/{id}` | Remove an import and the conversations no other import holds (`deleted`); 404 unknown (#141). |
| GET    | `/api/card-chat/{request_id}` | An open idea / code card's thread: `{kind, turns, plan, busy, rewriting, turns_left, tainted, origin_notes, can_rewrite}`; 404 unknown, 410 closed (#130). |
| POST   | `/api/card-chat/{request_id}` | `{text}` → the same plus `result` (`answer`, `no_approval`, `no_deny`, `plan_changed`, `plan_refused`, `rewrite_started`, `rewrite_refused`) and `reply`; 409 busy, 410 closed, 413 too long, 429 thread full. Never approves (#130). |
| POST   | `/api/watches/preview`    | Sentence (one detection-engine call) or spec → `{spec, words, backtest}`; saves nothing (#88). |
| GET/POST | `/api/watches`          | List / save watches (≤ 20; denied 3× in a row switches one off) (#88). |
| PATCH/DELETE | `/api/watches/{id}` | `{enabled?, daily_limit?, cooldown_minutes?}` / delete (#88). |
| GET    | `/api/tool-health`        | Every logged generated tool's health (#90).       |
| GET/PUT | `/api/screen-watch`      | Screen-watching switch, session state and vision route; PUT `{enabled}` (off also stops the session) (#147). |
| POST   | `/api/screen-watch/start` \| `/stop` | `{minutes}` ∈ 15, 60, 240 (409 while the switch is off) / stop (#147). |
| GET    | `/api/rules`              | Standing rules, pending "always do this?" offers, recent automatic runs (#78). |
| POST   | `/api/rules/offers/{id}/accept` | The user's yes: re-checks every limit, creates the rule (404 / 409) (#78). |
| POST   | `/api/rules/offers/{id}/dismiss` | "No thanks" (offered again only after 5 more clean approvals) (#78). |
| PATCH/DELETE | `/api/rules/{id}`   | `{enabled}` only / delete (#78).                  |
| POST   | `/api/rules/runs/{entry_id}/undo` | Undo one automatic run (two undos switch the rule off) (#78). |
| GET/PUT| `/api/remote`             | iPhone remote `{enabled, handle, idle_minutes}` (+ limits, `locked_fields`); can't be on without a valid own handle (#85). |
| GET/PUT| `/api/meeting-notes`      | `{enabled, engine apple / whisper}` (+ `engine_in_use`, `whisper_available`, `notes_dir`, `locked_fields`) (#86). |
| GET    | `/api/tools/{name}/health` | One tool: status, recent failures, ok runs, repair cooldown, `can_restore` (#90). |
| POST   | `/api/tools/{name}/restore-previous` | Put back the prior committed version (user click) (#90). |

`GET /api/tools` returns a plain JSON array `[{"name","description",
"is_generated"}, …]`; a loaded MCP tool also has `"kind": "mcp"` (#69). The handler walks the orchestrator's live tools
list first (built-ins and currently-loaded generated modules together,
deduplicated by `name`), then scans `agent-daemon/tools/generated/`
for any cold `.py` files that aren't yet loaded so the Manage Tools
view surfaces pending installs too. Descriptions come from the live
`smolagents.Tool.description` when the module is currently loaded;
for cold files the handler `ast.parse`s the module and reads the
first function's docstring.

`DELETE /api/tools/{tool_name}` validates that `tool_name` is a
Python identifier (400 otherwise), refuses any name that belongs to
a built-in (400), and returns 404 when no file exists at
`tools/generated/<tool_name>.py`. On success it calls
`Orchestrator.unload_dynamic_tool(tool_name)` (drops the tool from
the active agent list, evicts `sys.modules[f"tools.generated.{name}"]`,
rebuilds `self._agent`), unlinks the file, best-effort commits the
removal to the nested git repo (DONE.md #8), and returns 200 with
`{"status":"ok","tool_name":…,"unloaded":…}`.

`GET` / `PUT /api/daily-brief` (`routes/daily_brief.py`, #65) reads and
saves `{enabled, time "HH:MM", locked_fields}`; it applies live, no
restart. `POST /api/daily-brief/run` publishes a `daily_brief` event with
`trigger: "manual"`.

`GET` / `PUT /api/weekly-report` (`routes/weekly_report.py`, #128) reads and
saves `{enabled, day "mon".."sun", time "HH:MM", locked_fields}`, live.
`GET /api/weekly-report/week?weeks_ago=0..3` and `/weeks` (the last four)
return the deterministic report; `POST /api/weekly-report/run` returns
`{status, sent, report}` and publishes a `weekly_report` event unless the
week is empty.

`GET` / `PUT /api/foreman` (`routes/foreman.py`, #154) reads and saves
`{enabled, repos, bot_login, poll_seconds}` (GET also has `locked`, `gh`,
`last_poll`, `last_error`, `ready`, `needs_info`), live;
`POST /api/foreman/poll` looks at GitHub now, only while it is on.

`GET` / `PUT /api/web-search` (`routes/web_search.py`, #124) reads
`{enabled, provider, has_brave_key, no_key_provider, locked_fields}` and
saves `{enabled?, brave_key?}` (empty removes the key). The key is
write-only; a save is mirrored into `os.environ` so it applies at once.

## 4. Daemon modules (`agent-daemon/`)

| Path                          | Responsibility                                     |
|-------------------------------|----------------------------------------------------|
| `main.py`                     | FastAPI app, `/health`, `/ws/stream`,              |
|                               | `GET /api/tools`, `DELETE /api/tools/{name}`,      |
|                               | lifespan (orchestrator + listeners + memory).      |
| `config.py`                   | `settings` (provider, model paths, Groq models,    |
|                               | watch dirs). Loads `agent-daemon/.env` via         |
|                               | `python-dotenv`; shell exports win.                |
| `ai/mlx_engine.py`            | Async wrapper over `mlx_lm` (load/unload/swap).    |
| `ai/groq_engine.py`           | `GroqEngine`: same duck-typed surface as           |
|                               | `MLXEngine`, backed by Groq's OpenAI-compatible    |
|                               | chat API. load/unload/swap are bookkeeping only.   |
| `ai/idea_sources.py`          | `NextStepSuggester` (fixed `FOLLOW_UPS` list) and  |
|                               | `ChatGapDetector`; both publish `pattern_detected` |
|                               | with `metadata.source` (DONE.md #12).              |
| `ai/open_help.py`             | `OpenHelpSuggester`: asks "how could I help?"      |
|                               | over recent events, judge-scores ideas 0-10, keeps |
|                               | approve/reject feedback (DONE.md #13).             |
| `ai/setup_scan.py`            | `SetupScanner`: once-per-install scan (apps, shell |
|                               | history, Downloads, calendar) + starter catalog    |
|                               | (`ai/starter_catalog.json`); ≤3 judged ideas.      |
| `ai/friction.py`              | `FrictionDetector`: copy in A → paste in B loops   |
|                               | and app ping-pong → judged ideas.                  |
| `events/mail_watcher.py`      | Mail.app Envelope Index (read-only) → mail_received|
| `events/calendar_watcher.py`  | Upcoming meetings → event_starting_soon (with      |
|                               | `attendees` when known, #80; personal field).      |
| `events/clipboard_watcher.py` | Clipboard changes → clipboard_changed (app + kind, |
|                               | never content).                                    |
| `events/weekly_report.py`     | #128: one `weekly_report` event a week             |
|                               | (AGENT_WEEKLY_REPORT_DAY fri, _TIME 16:00, unless  |
|                               | AGENT_WEEKLY_REPORT=0; same-day catch-up; state in |
|                               | `~/.bot-inator/weekly_report.json`). Counts only,  |
|                               | built from the action journal, outcome store,      |
|                               | decision log, watch store and tool provenance with |
|                               | NO model call and no "time saved" number; a source |
|                               | it can't read is named. A "week" is the 7 days     |
|                               | ending at the report moment. An empty week sends   |
|                               | nothing. The orchestrator shows the text as a      |
|                               | thought + notification, never runs the agent.      |
| `events/foreman_watcher.py`   | #154: polls GitHub read-only every                 |
|                               | AGENT_FOREMAN_POLL_SECONDS (120) while             |
|                               | AGENT_FOREMAN=1. One `foreman_pr_ready` event per  |
|                               | pull request and head commit, one                  |
|                               | `foreman_needs_info` per question; `on_cleared`    |
|                               | when the item is done. State in                    |
|                               | `~/.bot-inator/foreman_state.json` (0600,          |
|                               | `AGENT_FOREMAN_STATE_PATH`); a card never answered |
|                               | is announced once more after a restart.            |
| `events/daily_brief.py`       | One `daily_brief` event a day at                   |
|                               | AGENT_DAILY_BRIEF_TIME (08:00) unless              |
|                               | AGENT_DAILY_BRIEF=0; same-day catch-up; state in   |
|                               | `~/.bot-inator/daily_brief.json`. Gathers calendar,|
|                               | last-24 h mail headers (no bodies; subjects        |
|                               | redacted for cloud engines) and due reminders,     |
|                               | read-only; names a source it can't read; never     |
|                               | prompts for a permission (#65). Sections added in  |
|                               | wave 14: "Waiting on" (#73, `ai/waiting_on.py`,    |
|                               | sent mail that asked something, unanswered for     |
|                               | AGENT_WAITING_ON_DAYS 1..14, default 3) and        |
|                               | "Look-ahead" (#77, `events/lookahead.py`: travel,  |
|                               | mail deadlines, clashes in the next 3 days, from   |
|                               | the brief's own sources; skipped checks named).    |
|                               | After the SCHEDULED brief only: ≤3 "draft a        |
|                               | nudge?" `draft_email` ideas (cooldown 7 d per      |
|                               | message id) and each look-ahead gap's built-in     |
|                               | offer (cooldown 7 d per gap key; dropped when it   |
|                               | resembles a declined idea), as `pattern_detected`. |
| `ai/privacy.py`               | Replaces personal text (iMessage, mail) in cloud   |
|                               | engines' prompts unless AGENT_CLOUD_PERSONAL_TEXT=1|
|                               | Also calendar `attendees` (`event_starting_soon`,  |
|                               | `meeting_prep`) and the brief's `waiting_on` /     |
|                               | `lookahead` in detection windows (#80). Meeting    |
|                               | prep drops attendee/sender email addresses (names  |
|                               | kept) under a cloud main engine (#80).             |
| `ai/preference_learning.py`   | Learns from the #79 decision log after each card   |
|                               | (off the event loop): 3 denials of a tool for one  |
|                               | trigger kind → stop offering it; shortened drafts  |
|                               | → "keeps drafts short". Saved as memories          |
|                               | (`kind=preference, source=approval`), recalled with|
|                               | every prompt; `routes/preferences.py` (#72).       |
| `ai/prepared_offers.py`       | `Preparer`: read-only preparation before a next-   |
|                               | step card (documents in Downloads → name, folder,  |
|                               | reminder; mail invites/deadlines → filled          |
|                               | `create_event`/`create_reminder`); ≤1 detection    |
|                               | call, 10 s; any failure = the plain offer. Wired in|
|                               | `NextStepSuggester(preparer=…)` (#76).             |
| `ai/permissions.py`           | Permission table + never-prompting checks (#59);   |
|                               | `GET /api/permissions` in `routes/permissions.py`. |
| `ai/idea_match.py`            | Declined-idea matching (names, model2vec, judge);  |
|                               | review/remove via `routes/ideas.py` (#56).         |
| `routes/tool_detail.py`       | `GET /api/tools/{name}`: summary, when it runs,    |
|                               | gate, inputs, sandbox, source (#61).               |
| `ai/idea_outcomes.py`         | `OutcomeStore` (`~/.bot-inator/idea_outcomes.json`,|
|                               | `AGENT_IDEA_OUTCOMES_PATH`): per idea card source, |
|                               | kind, verdict, runs, disabled/deleted; rates,      |
|                               | `judge_threshold` / `cooldown_multiplier`, removal |
|                               | candidates. `DecisionLog`                          |
|                               | (`~/.bot-inator/approval_decisions.json`,          |
|                               | `AGENT_APPROVAL_DECISIONS_PATH`): every non-timeout|
|                               | card decision, edited field names + facts only     |
|                               | (#79). Hooks: `_request_approval`, gated runs of   |
|                               | generated tools, tool disable/delete routes.       |
|                               | `routes/outcomes.py`; Debug tab section.           |
| `ai/activity_store.py`        | `~/.bot-inator/activity.db` (0600,                 |
|                               | `AGENT_ACTIVITY_DB`): allow-listed event kind/time |
|                               | fields, never content; 90 days. Every event is     |
|                               | recorded from `_handle_event`; switch              |
|                               | `AGENT_ACTIVITY_HISTORY` (settings key, default 1).|
|                               | Cleared by `clear_memory` and `DELETE /api/activity`|
|                               | (`routes/activity.py`) (#75).                      |
| `ai/routines.py`              | Deterministic routine mining over the history;     |
|                               | `python -m ai.routines --report` (#75).            |
| `ai/routine_ideas.py`         | `RoutineIdeaSource` (source `routine`): mines once |
|                               | a day, publishes `pattern_detected` (time routine →|
|                               | built-in `open_app`/`run_shortcut` in its slot;    |
|                               | else `generate_custom_tool`); cooldown per         |
|                               | candidate id (30 d); prompts see only `summary`;   |
|                               | `card_text` (evidence) is card-only.               |
|                               | `AGENT_ROUTINE_IDEAS=0` turns it off (#75).        |
| `ai/needs_reply.py`           | Deterministic "this mail asks the user something"; |
|                               | `NextStepSuggester(reply_judge=…)` turns it into a |
|                               | `draft_email` reply idea. User addresses: delivery |
|                               | headers + `AGENT_USER_EMAILS`. Notice              |
|                               | `needs_reply:personal_text_off` (info) under a     |
|                               | cloud engine with personal text off (#70).         |
| `events/meeting_prep.py`      | `MeetingPrepScheduler` (idea source + listener):   |
|                               | `event_starting_soon` → one read-only              |
|                               | `meeting_prep` event `AGENT_MEETING_PREP_MINUTES`  |
|                               | (1..10, default 10) before; `AGENT_MEETING_PREP`   |
|                               | (default 1). Orchestrator words it (≤6 lines) and  |
|                               | posts "Meeting prep: <title>" (#71).               |
| `ai/chat_context.py`          | Quick-ask context block for one chat prompt (#74). |
| `ai/mcp_client.py`            | `McpManager`: stdio MCP servers from               |
|                               | `~/.bot-inator/mcp_servers.json` (0600,            |
|                               | `AGENT_MCP_CONFIG_PATH`), logs in                  |
|                               | `~/.bot-inator/mcp_logs/`; tools named             |
|                               | `<server>__<tool>`, off until enabled, ≤15 loaded, |
|                               | gated unless the user marks one "runs without      |
|                               | asking". Notice `mcp_server_down:<server>:<n>`.    |
|                               | `routes/mcp.py` (#69).                             |
| `ai/skyfall.py`               | What the MCP client knows about Skyfall, the app   |
|                               | that clicks and types (#155): a 300 s call limit,  |
|                               | a chat Stop sent on as its `stop`, 14 chat steps,  |
|                               | only an immediate repeat skipped, and `ScreenIds`, |
|                               | which names the control on the approval card.       |
| `ai/github_client.py`         | #154: the few GitHub calls, each one `gh api`      |
|                               | process (argv list, text on stdin) with a ledger   |
|                               | row; refuses when off or when the repository is    |
|                               | not listed.                                        |
| `ai/foreman_cards.py`         | #154: builds the watcher's cards and the approved  |
|                               | call's arguments. Used by                          |
|                               | `Orchestrator._handle_foreman_event` and           |
|                               | `withdraw_foreman_card`.                           |
| `ai/orchestrator.py`          | Event loop, tool gating, subscriber fan-out,       |
|                               | dynamic-tool hot-reload (`load_dynamic_tools`).    |
| `ai/pattern_recognizer.py`    | Rolling 50-event deque fed by the orchestrator;    |
|                               | periodically prompts the main engine (configurable,|
|                               | `AGENT_PATTERN_ENGINE`) to identify                |
|                               | a repeating manual workflow and, when found, emits |
|                               | a `pattern_detected` event back onto the bus.      |
| `ai/memory.py`                | Long-term memory: SQLite + optional `sqlite-vec`   |
|                               | vector store at `~/.bot-inator/memory.db`.         |
|                               | `Memory.save_memory`/`recall_memory`,              |
|                               | module-level `save_memory`/`recall_memory` wrappers|
|                               | and `get_default_memory`/`set_default_memory` for  |
|                               | sharing one instance between orchestrator + tools. |
| `events/event_bus.py`         | Thread-safe pub/sub bridge to the asyncio loop.    |
| `events/mac_listeners.py`     | Spawns `_mac_app_helper.py` and forwards its JSON  |
|                               | output into the EventBus as `app_activated` events.|
| `events/_mac_app_helper.py`   | Subprocess: main-thread NSRunLoop + NSWorkspace    |
|                               | observer → stdout JSON lines. Never imported by    |
|                               | the daemon; launched via `subprocess.Popen`.       |
| `events/file_watcher.py`      | Watchdog-based FS observer on `settings.watch_dirs`.|
| `events/imessage_watcher.py`  | Read-only SQLite poll of `~/Library/Messages/chat.db`;|
|                               | emits `imessage_received` events for inbound texts.|
| `schemas/ws_messages.py`      | Pydantic models for every WS frame.                |
| `tools/*.py`                  | `smolagents.Tool` callables; registered via        |
|                               | `AVAILABLE_TOOLS` and passed into the Orchestrator.|
| `tools/generated/*.py`        | Agent-authored tools. Each file defines exactly    |
|                               | one `@tool` function whose name matches the        |
|                               | filename stem. Loaded via `importlib.util.spec_    |
|                               | from_file_location` on lifespan startup and after  |
|                               | `generate_custom_tool` writes a new module.        |
| `tools/meta_tool_generator.py`| Orchestrator-private `generate_custom_tool`        |
|                               | (not in `AVAILABLE_TOOLS`; never exposed to the    |
|                               | LLM). Drafts code → checks → critic → repair (≤3)  |
|                               | → emits `code_approval_request`                    |
|                               | → persists to `tools/generated/` → hot-reloads.    |
| `tools/draft_checks.py`       | `check_draft`: staged static + import checks on a  |
|                               | drafted module (DONE.md #11).                      |
| `tools/draft_critic.py`       | Grounded logic review of a draft against its spec; |
|                               | advisory, `AGENT_DRAFT_CRITIC=0` disables.         |
| `ai/taint.py`                 | #81 injection shield: `TurnTaint` per turn         |
|                               | (`begin_turn`, `mark_read`, `mark_context`,        |
|                               | `requires_card`, `notes_for` → `origin_notes`).    |
| `ai/action_journal.py`        | #83 History + Undo: `~/.bot-inator/actions.db`     |
|                               | (`AGENT_ACTIONS_DB`, 30 days); `routes/actions.py`.|
| `ai/egress_log.py`            | #82 privacy ledger: `~/.bot-inator/egress.db`      |
|                               | (`AGENT_EGRESS_DB`); hooks in `groq_engine`,       |
|                               | `orchestrator` (agent-loop client), `mlx_engine`,  |
|                               | `memory`, `mcp_client`, `tool_sandbox`, `open_url`;|
|                               | `routes/egress.py`. Kind `knowledge_snippets`      |
|                               | (#134): index snippets in a cloud Chat prompt, one |
|                               | row per send, sources + count, never the text.     |
| `ai/delivery.py`              | #87 right-moment delivery: busy gate, held offers  |
|                               | + Inbox `~/.bot-inator/held_offers.json`           |
|                               | (`AGENT_HELD_OFFERS_PATH`), settings               |
|                               | `delivery_settings.json`                           |
|                               | (`AGENT_DELIVERY_SETTINGS_PATH`), Pause, daily     |
|                               | cap, never-watch list; release loop task in        |
|                               | `main.py`; `routes/delivery.py`. Tests set         |
|                               | `AGENT_DELIVERY_BUSY_CHECKS=0`.                    |
| `ai/watches.py`               | #88 "Watch for…": `WatchStore`                     |
|                               | `~/.bot-inator/watches.json` (`AGENT_WATCHES_PATH`),|
|                               | `WatchSource` (idea source + time-watch listener,  |
|                               | source `watch`, trigger `watch:<id>`), `Compiler`  |
|                               | (sentence → spec, detection engine), backtest;     |
|                               | `routes/watches.py`.                               |
| `ai/tool_health.py`           | #90 generated-tool health: `tool_health.json`      |
|                               | (`AGENT_TOOL_HEALTH_PATH`); recorded in            |
|                               | `gated_forward` for every dynamic-tool call (raise |
|                               | or `status: error`); 2 repairable failures in a    |
|                               | week → a repair idea; `routes/tool_health.py`.     |
| `ai/tool_needs.py`            | #151 what a drafted tool needs, for the cards:     |
|                               | outside the sandbox (quits apps, Mail message      |
|                               | data, Apple Events to Terminal/Finder/System       |
|                               | Events, a blocked program, writes into ~/Library   |
|                               | or ~/.ssh, a -10004 / denied-exec dry-run refusal) |
|                               | and macOS permissions with `granted` state.        |
|                               | `needs` on the code card and the                   |
|                               | generate_custom_tool idea card ("will likely       |
|                               | need…"). Explains only: never sets trust, the box  |
|                               | stays off, Approve installs sandboxed.             |
| `ai/deferred_restart.py`      | #150 `POST /api/restart?when=idle`: restart once   |
|                               | no turn runs (`EventBus.consumer_busy`, queue      |
|                               | empty) and no approval / code card is open; one    |
|                               | pending restart; a plain restart cancels the wait. |
|                               | `restart_pending` in the settings view.            |
| `ai/standing_rules.py`        | #78 standing rules: offers, limits, deterministic  |
|                               | runs; `~/.bot-inator/standing_rules.json`          |
|                               | (`AGENT_STANDING_RULES_PATH`); hooks in            |
|                               | `_record_decision` (arg pattern + offer) and       |
|                               | `_handle_event` (run); undo listener on the        |
|                               | journal; `routes/rules.py`.                        |
| `ai/demonstration.py`         | #84 "Watch me": `DemonstrationController` (memory  |
|                               | only), `intercept` first in `_handle_event`;       |
|                               | trace → `pattern_detected` source `demonstration`. |
| `events/remote_channel.py`    | #85 iPhone remote: polls the own thread in         |
|                               | `chat.db`, mirrors eligible cards with a code,     |
|                               | answers phone turns (`source: "remote"`); excluded |
|                               | from `imessage_received`; `routes/remote.py`.      |
|                               | `changes <code> <comment>` on a pull request       |
|                               | review card (#154).                                |
| `events/meeting_notes.py`     | #86 meeting notes: offer at prep time, stop timer, |
|                               | transcript (0600, `~/.bot-inator/meetings/`) → one |
|                               | prepared offer; local engines only;                |
|                               | `routes/meeting_notes.py`. Optional `mlx-whisper`. |
| `events/screen_watcher.py`    | #147 screen-watch sessions: front-window capture   |
|                               | on switch / every 2 min while active → vision      |
|                               | description → signal-only `screen_seen` event.     |
| `tools/read_front_window.py`  | #89 front-window text via the app's Accessibility  |
|                               | bridge (`bridge`, WS routed in `main.py`).         |
| `ai/knowledge_index.py`       | #134 local knowledge index: `~/.bot-inator/        |
|                               | knowledge.db` (0600, `AGENT_KNOWLEDGE_DB`) +       |
|                               | `knowledge_index.json`                             |
|                               | (`AGENT_KNOWLEDGE_SETTINGS_PATH`); sources mail,   |
|                               | folders, chats, meeting notes, all off by default; |
|                               | FTS5 + sqlite-vec; `KnowledgeIndexer` started in   |
|                               | `main.py`; `routes/knowledge.py`. #137–#141: the   |
|                               | registry's five sources appended to `SOURCES`,     |
|                               | per-source `options` (validated; bad stored value  |
|                               | → defaults + `options_error`), `get_options` /     |
|                               | `set_options` (narrowing deletes at once; options  |
|                               | generation stops a pass listed with old options);  |
|                               | off resets cloud, page text and the import list;   |
|                               | Forget keeps the keep-out lists. Browser page text |
|                               | needs its own switch AND `AGENT_WEB_SEARCH`, and is|
|                               | fetched only while the #119 guard allows (Index now|
|                               | too: else `deferred:` title-only rows).            |
| `ai/knowledge_sources/`       | #137–#141 read-only readers (`imessage`,           |
|                               | `calendar`, `notes`, `browser`, `ai_exports`), one |
|                               | interface (`NAME`, `TITLE`, `DESCRIPTION`,         |
|                               | `TAINT_LABEL`, `DEFAULT_OPTIONS`,                  |
|                               | `validate_options`, `listing`, `choices`);         |
|                               | `__init__.py` is the ordered registry. Browser page|
|                               | text is a web_search ledger row, tool              |
|                               | `knowledge_browser`.                               |
| `ai/card_chat.py`             | #130 chat on idea / code cards: in-memory threads  |
|                               | per request id (`CardChatStore`, dropped on close),|
|                               | consent words answered without a model, idea chat  |
|                               | on the main engine (`PLAN_*` markers), code chat on|
|                               | the drafting engine (`CODE_CHANGE` → old card      |
|                               | resolved not approved, `meta_tool_generator`       |
|                               | re-drafts onto a new card, ≤ 3 per build); scrub   |
|                               | per role (#31/#51); `routes/card_chat.py`.         |
| `ai/knowledge_retrieval.py`   | #134 Chat retrieval: top-5 snippets in the Chat    |
|                               | prompt (chat window, Quick Ask, iPhone remote),    |
|                               | labelled data-not-instructions, cite the source.   |
|                               | Cloud engine: cloud-toggled sources only and only  |
|                               | with personal text allowed (#31), ledger row per   |
|                               | send. Marks the turn (`TurnTaint.mark_retrieved`); |
|                               | no Always-allow / countdown in such a turn; past   |
|                               | chat indexed after the reply (without it when the  |
|                               | turn used snippets). #137–#141 nouns: message,     |
|                               | calendar event, note, web page, AI chat; card      |
|                               | labels = each reader's `TAINT_LABEL` (`ai/taint`). |

## 5. Inference engines

`main._build_engines()` builds three engines from `settings.provider`
(`AGENT_PROVIDER`, per role `AGENT_PROVIDER_<ROLE>`): `local` (default) →
`MLXEngine`; any preset in `providers.PRESETS` → `OpenAICompatibleEngine`
(`ai/groq_engine.py`; the class is still named `GroqEngine`, with the new
name as an alias) via `build_engine(settings, provider, role)` (#97). Each
has its own `asyncio.Lock`. Eager-loading is
serialised to avoid `huggingface_hub` lock contention.

| Engine             | Local (MLX)                         | Groq (`GROQ_*_MODEL`)       | Used by                                         |
|--------------------|-------------------------------------|-----------------------------|-------------------------------------------------|
| `engine` (main)    | Hermes-3-Llama-3.1-8B-4bit          | `openai/gpt-oss-120b`       | smolagents tool loop; pattern detection and idea sources by default. |
| `analysis_engine`  | Qwen2.5-1.5B-Instruct-4bit          | `openai/gpt-oss-20b`        | `_analyse_event` → `evaluate_event`.            |
| `drafting_engine`  | Qwen2.5-Coder-14B-Instruct-4bit     | `openai/gpt-oss-120b`       | `generate_custom_tool` drafts + `draft_critic`. |

The detection engine is picked by `main._select_detection_engine` from
`AGENT_PATTERN_ENGINE` (`main` / `analysis` / `drafting`).

smolagents adapter: MLX engines use the custom `_MLXModel` with the
`<tool_call>` parser; every OpenAI-compatible engine plugs into
`OpenAIServerModel` through `_make_groq_model_class`, whose Groq
workarounds act only on their specific failures and stay on for all.

**Presets (#97, `agent-daemon/providers.py`).** One provider kind, the
OpenAI chat-completions format; a preset fills in the base URL, the
settings keys (`<PREFIX>_API_KEY`, `_API_BASE`, `_<ROLE>_MODEL`; Groq keeps
`GROQ_*`) and default models where confirmed (Groq, Anthropic). The others
ship no default model: Settings lists the provider's own `GET /models`
(`POST /api/providers/{id}/models`) and runs a one-request check
(`POST /api/providers/{id}/test`, `routes/providers.py`, recorded in the
privacy ledger unless the base is loopback). OpenAI gets
`max_completion_tokens` instead of `max_tokens` (`Preset.token_param`). A
preset is `tested` only after a recorded live run; the picker labels the
others "Untested". `PUT /api/settings` takes `preset_settings` and refuses
a preset in use with no key, base URL or model for its roles.

When `analysis_engine` is not supplied the orchestrator falls back to
the main engine, so tests and simpler deployments still work with a
single model.

`app_activated` events no longer start the tool-calling agent
(`_AGENT_TRIGGER_EXCLUDED_EVENT_TYPES`); they still feed pattern
detection.

- `generate(prompt, max_tokens)` — the hot path driven by the orchestrator's
  smolagents adapter on the main engine.
- `evaluate_event(event_context, max_tokens=128)` — single-shot plain-text
  analysis of a macOS event, executed on `analysis_engine`. Uses
  `EVENT_ANALYSIS_SYSTEM_PROMPT`, applies the tokenizer chat template
  when available, strips `<think>…</think>` blocks, and returns a
  one-to-two sentence summary. Runs **alongside** the orchestrator tool
  loop, not in place of it.

Only `mlx-community/*` repos are supported locally; vanilla HF PyTorch
checkpoints do not load under `mlx_lm.load`. `GroqEngine` implements the
same methods over HTTP.

Config lives in `agent-daemon/.env` (template: `.env.example`):
`AGENT_PROVIDER`, `AGENT_PATTERN_ENGINE`, `AGENT_DRAFT_CRITIC`,
`GROQ_API_KEY`, `GROQ_API_BASE`, `GROQ_MAIN_MODEL`,
`GROQ_ANALYSIS_MODEL`, `GROQ_DRAFTING_MODEL`, and the same five per other
preset (#97).

## 6. Tools (Phase 1 Sprint final)

Registered in `tools/__init__.py::AVAILABLE_TOOLS` and wired via
`main.py`. Tools listed in `tools/__init__.py::READ_ONLY_TOOL_NAMES`
bypass the approval gate and run inline; all other tools still emit an
`approval_request` and wait on the user.

| Tool               | Read-only | Effect                                            |
|--------------------|-----------|---------------------------------------------------|
| `read_active_tab`  | ✅         | AppleScript; most recently active browser, then  |
|                    |           | Chrome, then Safari; URL/title.                   |
| `read_active_tab_text`| ✅      | AppleScript JS → innerText of the active tab,     |
|                    |           | truncated; sensitive sites refused; cloud         |
|                    |           | placeholder per #31.                              |
| `open_url`         |           | Opens a URL with `open`.                          |
| `web_search`       | ✅*        | #124. Off until `AGENT_WEB_SEARCH=1` (7c). Brave  |
|                    |           | Search API with the user's key                    |
|                    |           | (`AGENT_BRAVE_API_KEY`); with no key it answers   |
|                    |           | "add a Brave key" and sends nothing (no no-key    |
|                    |           | provider ships: none had terms that allow it).    |
|                    |           | Query ≤ 200 chars, 1-10 results. One ledger row   |
|                    |           | per request (kind `web_search`).                  |
| `fetch_page`       | ✅*        | #124. http(s) only; every resolved address must   |
|                    |           | be public, the connection is pinned to it, ≤ 3    |
|                    |           | redirects each re-checked; readable text ≤ 20,000 |
|                    |           | chars; no cookies, no JavaScript. Needs no key.   |
| `recall_activity`  | ✅         | #126. Timeline for a day or ≤ 14 days from        |
|                    |           | `activity.db` (kinds and times, never names) and  |
|                    |           | `actions.db` (what the agent did, undone or not); |
|                    |           | ≤ 100 lines. Journal paths are shortened to       |
|                    |           | folder + extension for a cloud engine.            |
| `find_contact`     | ✅         | #127. Name → name, emails, phones, organisation   |
|                    |           | through the menu bar app (`ContactsBridge`); name |
|                    |           | ≥ 2 chars, ≤ 10 results, no list-all, no write.   |
|                    |           | Several matches: the model must ask which. Result |
|                    |           | is the placeholder for a cloud engine (#52).      |
| `weekly_report`    | ✅         | #128. The week's counts (`weeks_ago` 0-3).        |
| `open_github_issue` |           | #154. Off until `AGENT_FOREMAN=1` (7c). One issue |
|                    |           | in a listed repository, by default labeled        |
|                    |           | `agent` (and `tier:N`), as the user.              |
| `review_pull_request` |           | #154. `approve` or `request_changes` (needs a     |
|                    |           | comment), as the user. Never merges; refuses to   |
|                    |           | approve with auto-merge on, on a draft, or after  |
|                    |           | commits the user was not shown.                   |
| `comment_on_issue` |           | #154. One comment, as the user.                   |
| `foreman_status`   | ✅         | #154. What the watcher saw last: ready pull       |
|                    |           | requests and open questions. Sends nothing.       |
|                    |           | Outside text (kind `github`).                     |
| `show_notification`|           | Posts a macOS notification via `osascript`.       |
| `read_clipboard`   | ✅         | `pbpaste` → string.                              |
| `write_clipboard`  |           | `pbcopy` ← string.                                |
| `summarize_file`   | ✅         | Metadata + ≤2 KB preview for text files.         |
| `move_file`        |           | Moves a file into an existing directory; optional |
|                    |           | `new_name` (plain name, no separators, no leading |
|                    |           | dot, keeps the extension if omitted); never       |
|                    |           | overwrites an existing file (#76).                |
| `send_imessage`    |           | NOT registered (the user doesn't want it). The    |
|                    |           | iPhone remote (#85) sends to the own handle only, |
|                    |           | as chat-channel output, never as a tool.          |
| `remember_preference`| ✅       | Persists a user preference string into the shared |
|                    |           | `Memory` at `~/.bot-inator/memory.db`. Asks first |
|                    |           | in a turn that read outside text (#81).           |
| `find_files`       | ✅         | Spotlight (`mdfind`) by name or content, optional |
|                    |           | folder and kind; newest first, ≤50 results.       |
| `list_shortcuts`   | ✅         | `shortcuts list` → the user's Shortcut names.     |
| `run_shortcut`     |           | `shortcuts run <exact name>`, optional text input |
|                    |           | (temp file via `--input-path`); returns stdout.   |
| `create_note`      |           | AppleScript → Notes.app: new note (text via argv, |
|                    |           | HTML-escaped).                                    |
| `append_note`      |           | Appends to the one note with that exact title.    |
| `list_windows`     | ✅         | Quartz window list (app + title; titles need      |
|                    |           | Screen Recording).                                |
| `open_app`         |           | `open -a` on an `.app` found in the Applications  |
|                    |           | folders.                                          |
| `read_email`       | ✅         | Body of one Mail.app message by id (`.emlx`).     |
| `draft_email`      |           | AppleScript → Mail.app: opens an UNSENT draft     |
|                    |           | (text via argv, recipients validated);            |
|                    |           | `reply_to_message_id` makes a threaded reply.     |
|                    |           | Drafts only: no send tool exists (#63).           |
| `brief_me`         | ✅         | Today's brief on demand: meetings, last-24 h mail |
|                    |           | headers, reminders due (#65).                     |
| `list_events`      | ✅         | Calendar events in a range, via the menu bar      |
|                    |           | app's EventKit (#60; app must be running).        |
|                    |           | `attendees`: other people's names only, never     |
|                    |           | addresses (#80).                                  |
| `create_event`     |           | Adds a Calendar event (app's EventKit; default    |
|                    |           | calendar unless one is named).                    |
| `list_reminders`   | ✅         | Reminders (EventKit/AppleScript), soonest first.  |
| `read_front_window`| ✅         | #89: the front window's Accessibility text, once, |
|                    |           | through the menu bar app (WS `screen_text_*`;     |
|                    |           | Accessibility is the app's). Only in a turn the   |
|                    |           | user started (chat / quick ask); never password   |
|                    |           | fields, never-watch apps, bot-inator's own or     |
|                    |           | browser windows (use `read_active_tab_text`);     |
|                    |           | cloud placeholder per #31; marks the turn (#81).  |
| `create_reminder`  |           | Adds a reminder (optional due date, list, notes). |
| `<server>__<tool>` |           | An MCP server's tool (#69): listed in Tool        |
|                    |           | Manager, off until enabled, gated unless the user |
|                    |           | marked it "runs without asking" (the server's     |
|                    |           | `readOnlyHint` never changes the gate). Results   |
|                    |           | are untrusted data; redacted for cloud engines.   |
| `repair_generated_tool`|        | #90: drafts a fix for a failing generated tool    |
|                    |           | from its recorded failure and spec (checks + dry  |
|                    |           | run), then a code-review card with a diff         |
|                    |           | (`previous_code`); installs only on approval      |
|                    |           | (provenance `source="repair"`). Needs approval.   |
| `generate_custom_tool`|         | Meta-tool: drafts a new `@tool` module on the     |
|                    |           | main engine, runs static safety checks, emits a   |
|                    |           | `code_approval_request` for human review, and —   |
|                    |           | on approval — installs it into                    |
|                    |           | `tools/generated/` and hot-loads it.              |

**Accessibility (#74).** The quick-ask hotkey reads the front app's
selected text through Accessibility (`AXIsProcessTrusted`, never the
prompting variant) only when the user chose to include it;
`ai/permissions.py` lists it as the `accessibility` row.

**Web tools' card rule (#124).** ✅* above: `web_search` and `fetch_page`
are in `READ_ONLY_TOOL_NAMES`, and the orchestrator takes the bypass away
per `tools.web_search.needs_card` (`_web_call_needs_card`; it can only add
a card, and an error in the rule means a card): (a) any turn the user did
not start gets a card; (b) any turn that has read anything other than
these tools' own results (an email, the open tab, a file, the clipboard, a
window, contacts, an MCP result, a marked event; `TurnTaint.read_kinds`)
gets a card showing the exact query or URL; (c) otherwise `web_search`
runs with no card; (d) `fetch_page` runs with no card in a turn that read
nothing, and after a search only for a URL that search returned
(`Orchestrator._turn_web_urls`, reset each turn) or one the user typed.
Both results mark the turn as outside text (kind `web_result`, apart from
`web_page`, the user's open tab).

**Contacts origin (#127).** A `find_contact` result is recorded with
`TurnTaint.note_own_read` and does not mark the turn (it is the user's own
data). A later card's target argument found in it gets the origin line
"from your contacts", also in an otherwise unmarked turn. A contacts read
does count as private text for the web tools' rule above.

`find_files` (#126) takes `since` / `until` (ISO dates, "today",
"yesterday"); an empty query is legal with a date or folder. Dated results
use date added where present, else creation date (`date_used`).

`tool_result` thoughts emitted for read-only invocations are prefixed
with ``"<name> (read-only)"`` so the MenuBar stream still reflects
every call.

**Generated tools run sandboxed (#22).** `load_dynamic_tools` never imports
a generated module in the daemon. `tools/tool_sandbox.py` imports it in a
`sandbox-exec` child (`describe`) and registers a `SandboxedTool` proxy with
the same name, description, inputs and output type; each `forward` runs the
real tool in a fresh child (JSON args in, JSON result out, timeout
`AGENT_TOOL_SANDBOX_TIMEOUT`, default 60 s; background threads may keep the
child alive up to `AGENT_TOOL_SANDBOX_LINGER`, default 1 h). Profile: writes
under `$HOME` except `~/Library`, `~/.ssh`, `~/.bot-inator`, shell start-up
files and the repo (incl. `tools/generated`); reads everywhere except
`~/.ssh`, `~/.bot-inator`, `agent-daemon/.env`; network only when the AST
shows a network-module import (`network_allowed`, `sandbox_note` on the
proxy); exec only Python, `osascript`, `open`, `shortcuts`, `mdfind`. The
child has a minimal env and `dotenv` disabled. The two file rules come from
`tool_sandbox.closed_paths`. The draft dry run (`tools/draft_dry_run.py`)
closes the same paths (#114): what lies under the real home at the same
`~`-relative place in its fake home (`moved_home`; the repo too when it is
under the home), and the real home's read rule as it is. Its child starts
in the fake home, as this one starts in `$HOME`. So a draft that keeps a
file in `~/.bot-inator` fails before review, and the dry run's last hard
problem tells the drafter why (`protected_path_note`: only on a failed
file operation, never on a mere mention). The drafting prompt,
`generate_custom_tool`'s description and the critic's prompt send a tool's
own files to `~/Documents/bot-inator/` (`TOOL_FILES_DIR`; advice, not
enforced). Rule paths are written unescaped (`_q`): `sandbox-exec` does not
decode `\uXXXX`. The approval gate and
`tool_result` thoughts wrap the proxy unchanged. A built-in the generated
tool calls runs in the child with no second approval: the user approved the
source and approves each call of the generated tool. A sandbox that is
missing or fails its self-test means no generated tool loads (a
`tool_result` thought per tool, files left in place); `AGENT_TOOL_SANDBOX=0`
restores the in-process import. Residual risk: `open` and `osascript` can
ask other apps (Terminal, Script Editor) to run code outside the sandbox.

## 7. UI (`MenuBarUI/`)

SwiftUI MenuBar app with an AppKit shell:

- `MenuBarUIApp.swift` — `AppDelegate` launches the WS connection and the
  `ApprovalPresenter` at `applicationDidFinishLaunching`, so thoughts and
  approvals are collected regardless of popover state. `RootPopoverView`
  is a `TabView` with two tabs: "Thoughts" and "Debug". A `WindowGroup`
  scene named `tool-manager` hosts `ToolManagerView`; the status-bar
  popover shows a gear button that calls `openWindow(id: "tool-manager")`
  to bring it forward. Wave 15: the popover and "Open in window" also have an
  "Inbox" tab (`OfferInboxView`, badge = Inbox count), the button bar has
  `PauseMenu` (1 h / until tomorrow / until I resume) and a
  `PrivacyLedgerTodayLabel` line; the menu bar icon shows a pause glyph
  while paused and the Inbox count. One `DeliveryViewModel` (owned by
  `AppDelegate`, refreshed on every status frame) is shared by the menu, the
  Inbox, Settings > Delivery and Debug. Settings embeds `WatchesView`
  ("Watch for…", #88), `DeliverySettingsView` (#87), `ActionHistoryView`
  (History + Undo, #83) and `PrivacyLedgerView` (#82); Debug shows the
  delivery state, busy checks and today's ledger line; `ApprovalAlert`
  shows `originNotesSection` first (#81); `CodeReviewAlert` diffs against
  `previousCode` for a repair (#90).
  Wave 16: the popover has a "Watch me…" button (#84, also ⌃⌥⌘R via
  `RecordHotKeyController`, `DemonstrationPanelController`) and
  `MeetingRecorderMenuItems` ("Take meeting notes now" / "Stop taking
  notes", #86); the menu bar icon shows `record.circle.fill` while a
  demonstration records (the pause glyph wins). Settings embeds
  `MeetingNotesSettingsView` (#86), a "Watch me" record-shortcut picker
  (#84), `RemoteSettingsView` (#85) and `RulesView` ("Standing rules",
  #78). `NoticeBanner` shows Undo for a `kind: "undo"` notice action;
  `WebSocketManager` closes the open card on `approval_resolved` (#85),
  routes `meeting_record_offer` / `_stop` to `MeetingRecorder` and its
  state / audio frames back; quick-ask has "Include this window's text"
  (#89, only with Accessibility); the privacy ledger labels kind
  `imessage` "iMessage to you".
  #154: `ForemanSettingsView` (Settings → Features) and `ForemanReviewSection`,
  which `ApprovalAlert` shows on a `review_pull_request` card in place of text
  fields (the card's extra `auto_merge` argument greys out Approve; the daemon
  never passes it to the tool).
- `Services/WebSocketManager.swift` — publishes `@Published messages`,
  `pendingApproval`, `lastStatus`, and a `DebugStats` struct (frame
  counts by type, thought counts by stage, decode-error ring buffer,
  connect attempts, last raw frame). Single persistent URLSession WS task.
- `Services/ApprovalPresenter.swift` — subscribes to `pendingApproval`
  **and** `pendingCodeApproval` and renders `ApprovalAlert` /
  `CodeReviewAlert` inside a floating, non-activating panel. No card
  activates the app (#152): full cards take the keyboard when shown, the
  user's app stays frontmost, and it has the keyboard back once the card is
  answered. `.nonactivatingPanel` must be set when the panel is created.
- `Views/ThoughtStreamView.swift` — scroll-back log inside the popover.
- `Views/DebugView.swift` — in-app diagnostics tab: connection state,
  frame/stage counters, recent decode errors, last raw frame, and a
  placeholder for future tools (daemon log tail, listener health,
  manual event injection). `resetDebugStats()` clears counters.
- `Views/ApprovalAlert.swift` — approve / deny + optional note. For
  `send_imessage` requests, the generic JSON args view is replaced with
  an editable "To" field and multi-line message `TextEditor`; on
  Approve the view builds an `edited_args` payload
  (`{"args": [], "kwargs": {"target_number", "message"}}`) that the
  daemon substitutes into the actual tool call.
- `Views/CodeReviewAlert.swift` — strict-HITL window for
  `code_approval_request`. Displays `tool_name` and `description` at
  the top and the proposed Python module body in a monospaced,
  scrollable `TextEditor` bound to a `@State` buffer so the user can
  edit before installing. Primary action **Approve & Install**, secondary
  **Deny**. On approve the view sends a `code_approval_response` with
  `edited_code` only when the buffer diverges from the original.
- `Views/ToolManagerView.swift` — standalone resizable macOS window
  (default 520×420). On appear, hits `GET /api/tools` via
  `URLSession.shared.data(for:)` and renders a SwiftUI `List` of
  `ToolRow` items. Built-in rows show a `hammer` SF Symbol; agent-
  authored rows show a `sparkles` badge and a trailing destructive
  trash button. Trash tap presents a confirmation dialog; on
  confirm, sends `DELETE /api/tools/{name}` and reloads the list
  (on 204 or 404). A top-right refresh button re-fetches. Errors
  surface inline via a banner.
- `Views/DailyBriefSettingsView.swift` — Settings section "Morning brief":
  on/off toggle, time of day, **Brief me now** (#65). Saves through
  `/api/daily-brief` as soon as a value changes.
- `Views/ApprovalAlert.swift` has a `draft_email` card (#63): To, Cc,
  Subject, Body editable; states that only a draft is created.

Idea sources (wave 10, #66): open-help asks the model only after a new
content event (`file`, `mail_received`, `imessage_received`,
`event_starting_soon`); an app name or window title no longer grounds an
idea; ideas whose whole job is switching, toggling, listing or counting
apps are dropped deterministically in open-help, friction and the pattern
recognizer. A new watcher's event type must be added to
`CONTENT_EVENT_TYPES` in `ai/open_help.py` before open-help reacts to it.

Tool summaries (wave 11, #64): `approval_request` for
`generate_custom_tool` and `code_approval_request` carry an optional
`summary` (plain sentences: what it does, when it runs, what it touches,
that each use asks first), built by `ai/tool_summary.py` (one
analysis-engine call bounded at 5 s; deterministic fallback). For code
review the "touches" sentence is derived from the drafted source, not the
model. Provenance stores `summary`; `GET /api/tools/{name}` returns it as
`plain_summary` (null for built-ins and older tools). The summary prompt
is scrubbed with `privacy.scrub_idea_text`.

Built ad-hoc via `swiftc` against macOS 14.0+ (arm64); artefact at
`MenuBarUI/MenuBarUI/build/MenuBarUI.app`.

## 8. Phase status

Moved to [DONE.md](DONE.md) (finished phases 1–5.2 and the open-help
source, items #1–#13) and [todo.md](todo.md) (open work). Phase 5,
tool-idea quality, is still open.

## 9. Open questions / follow-ups

Moved to [todo.md](todo.md), items #14–#32 (old question numbers kept in
brackets). New open questions go there, not here.
