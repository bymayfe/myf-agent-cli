# MYF Engine Protocol (v1)

One Python engine process owns sessions, the coordinator chat, pipeline runs and
permission decisions. The terminal CLI and the web UI are thin clients of the same
engine, so a run started in one is visible and controllable in the other.

## Process & transport

- Engine = `agent_system/web_server.py` (evolved), default `127.0.0.1:3005`.
- On start it writes `~/.myfcli/engine.json`:
  `{"pid": int, "port": int, "token": "<random 32 hex>", "started_at": iso, "version": "1"}` (file mode 0600).
  The directory is `~/.myfcli` (`MYF_ENGINE_DIR` overrides it). The engine removes the file on shutdown
  (only if its `pid` is its own). Starting a second engine while a healthy one is registered exits with code 0.
- Bind is `127.0.0.1` by default; `--host`/`MYF_WEB_HOST` is opt-in and prints a warning (auth still required).
- Every `/api/*` request must send `Authorization: Bearer <token>`; missing/wrong -> 401.
  Exception: `GET /api/health` (no auth) returns `{"ok": true, "version": "1"}`.
- The Next.js server reads the token from `~/.myfcli/engine.json` server-side and proxies;
  the browser never sees the token. CORS: none (same-origin via Next proxy).
- Clients start the engine if `engine.json` is missing or `/api/health` fails
  (`python web_server.py --port 3005`, detached), then wait up to 15 s for health.

## Events (Server-Sent Events)

`GET /api/events?session=<id>&since=<seq>` — `text/event-stream`. Each event:

```
id: <seq>
event: <type>
data: <json>
```

On connect the engine first sends one `session` snapshot **without `id:`/`seq`** (so client seq tracking is
not disturbed), then replays buffered events with `seq > since` (default 0; `Last-Event-ID` is honoured when
`since` is absent), then streams live. Unknown session -> 404.

Common JSON fields: `seq` (int, per-session, monotonic), `ts` (iso), `session` (id),
`run` (run id or null). The engine keeps the last 2000 events per session in memory;
`since` replays newer ones (reconnect / second client joining mid-run). Heartbeat
comment line `: ping` every 15 s.

| type | data (besides common fields) | notes |
|---|---|---|
| `session` | `{project_dir, title, mode, provider, model}` | sent on connect and on change |
| `chat.user` | `{text, client}` | a user message, whichever client sent it |
| `chat.token` | `{role: "assistant"\|"thinking", text}` | coordinator streaming |
| `chat.done` | `{text, plan?: str, start_pipeline: bool, error?: str}` | full assistant message; `plan` = text between `<<PLAN>>` markers; `start_pipeline` = coordinator approved / `/run` typed (client then POSTs a run); `error` set (text "") when the LLM call failed (an `error` event is also sent) |
| `run.started` | `{run, brief, options, agents: [{id, role, name, model}]}` | |
| `agent.started` | `{agent, role, name, model, step, total}` | |
| `agent.token` | `{agent, text}` | LLM output streaming (may be high volume; clients may coalesce) |
| `agent.done` | `{agent, status: "ok"\|"error"\|"partial", files: [paths], seconds, tokens?, error?}` | `agent` = agent id; `partial` = tests failing / QA loop re-queued; `tokens` is a chars/4 estimate |
| `chat.applied` | `{files: [str], tests: {ok, ran, passed} \| null, next: bool, turn, reverted?: bool}` | mode 3 (`execution_mode=interactive`, `chat_auto_apply`): the reply's `# FILE:` blocks were written through the harness and tests ran (`tests` null when nothing was written). `next` = tests failed and the engine sends the output back to the model itself (a `chat.user` with `client: "auto"`, then a new `chat.done`); at most 3 such turns. `reverted`: this turn lowered the passing count, so the files went back to the best state of this message's turns. `files: []` with `next: true`: the first reply announced code but had no file blocks; the engine asks the model to write them |
| `file.written` | `{path, agent, op: "create"\|"patch"\|"full", added, removed, diff}` | `diff` = unified diff, truncated to 20 KB |
| `file.rejected` | `{path, agent, reason, detail}` | reasons from brain: patch_not_found, syntax_guard, role_forbidden, out_of_scope, ... |
| `test.result` | `{ok, passed, failed, errors, error_type, file, summary}` | summary ≤ 4 KB |
| `progress` | `{turn, max_turns, no_progress, passed, total, action}` | from ProgressTracker (`action` = continue\|strategy\|stop; `passed`/`total` null when unknown) |
| `budget` | `{llm_calls, max_llm_calls, minutes, max_minutes}` | after each LLM-call charge |
| `permission.request` | `{id, action, resource, agent, internal: bool, default, options: [{key,label}]}` (see shapes below) | choices have the CLI menu meaning (1 once, 2 file, 3 dir, 4 action, 5 project sandbox, 6 global, 7 deny) |
| `permission.resolved` | `{id, choice, by}` | first answer wins; `by` = client name, `"timeout"` or `"cancel"` |
| `log` | `{level, text}` | anything printed by the pipeline thread (stdout proxy), ANSI stripped |
| `run.finished` | `{run, status: "success"\|"partial"\|"failed"\|"cancelled", summary, files}` | |
| `error` | `{message}` | engine-level error |

## Commands (JSON over HTTP, all require auth)

Errors are `{"error": "<message>"}` with a 4xx/5xx status (401 unauthorized, 404 unknown id, 409 conflict).

| method & path | body | result |
|---|---|---|
| `GET /api/health` | – | `{ok, version}` (no auth) |
| `GET /api/sessions` | – | `{sessions:[{id, title, project_dir, updated_at, running, active}]}` (+ legacy keys `session_id, path, folder_name, ...`) |
| `POST /api/sessions` | `{title?, project_dir?}` | `{id, title, project_dir}`; does not activate (message/run/folder activate implicitly) |
| `POST /api/sessions/{id}/activate` | – | `{ok, id, project_dir, title, mode, provider, model}`; 409 while a run is active on another session |
| `POST /api/sessions/{id}/folder` | `{path, create: bool}` | `{ok, project_dir}`; same safety rules as CLI `/cd` (`core/project_folder.py`); 400 for dangerous/missing paths, 409 during a run |
| `POST /api/sessions/{id}/message` | `{text, client: "cli"\|"web"}` | `202 {ok, queued}`; coordinator chat streams via events; `queued: true` when a run is active (stored as additional instruction, no LLM reply) |
| `POST /api/sessions/{id}/runs` | `{brief?, options: {full_autonomy: bool, sandbox: bool, start_from_role?: str, resume?: bool}}` | `202 {ok, run, session}`; 409 if a run is active; brief defaults to the approved plan (400 if none); `resume` continues from `.myfcli/checkpoint.json`; `sandbox:false` clears a previous sandbox grant |
| `POST /api/runs/{run}/cancel` | – | `{ok, run}`; cooperative cancel (checked at agent boundaries, before each LLM call and per streamed token; a running pytest/subprocess finishes first); pending permission requests resolve `7` by `cancel`; `run.finished` status `cancelled`; 404 if not running |
| `POST /api/permissions/{id}` | `{choice: "1".."7", client}` | `{ok, resolved, choice}`; first answer wins (`ok:true`); a later answer gets `ok:false, resolved:true` and the winning `choice`; 404 unknown id, 400 bad choice |
| `GET /api/sessions/{id}/files` | – | `{files:[{path,size}]}` (hidden/vendor dirs skipped) |
| `GET /api/sessions/{id}/file?path=` | – | `{path, content, size, truncated, binary}`; contained to the project dir (403 on escape), 1 MB cap |
| `GET /api/settings` / `PATCH /api/settings` | partial settings | both return the settings object (shapes below, plus legacy extras `mode, temperature, providers, ...`); PATCH emits `session` |
| `GET /api/models?provider=` | – | `{provider, active, models:[names]}` (`config.list_provider_models`); `&detail=1` adds legacy `items` |
| `POST /api/shutdown` | – | authenticated graceful stop (cancels runs, removes engine.json) |

### Response / payload shapes (normative)

- `GET /api/sessions` -> `{"sessions": [{id, title, project_dir, updated_at, running: bool, active: bool}]}`.
  Clients start on the session with `active: true` (else most recent).
- `GET /api/settings` -> `{provider, model, execution_mode, permission_mode, think_mode, num_ctx, max_output_tokens}`.
- `PATCH /api/settings` body: any subset of `{provider, model, execution_mode, think_mode}`; returns the full settings object. `model` is the bare model name (e.g. `qwen3.5:9b`); the engine adds the provider prefix.
- `GET /api/models?provider=` -> `{"provider": str, "active": str, "models": [str]}`.
- `GET /api/sessions/{id}/files` -> `{"files": [{"path": str, "size": int}]}`; `GET .../file?path=` -> `{"path", "content"}`.
- `permission.request` data: `{id, action, resource, agent, internal, default: "1"|"7", options: [{"key": "1", "label": "Bir kez izin ver"}, {"key":"2","label":"Bu dosyaya hep izin ver"}, {"key":"3","label":"Bu klasöre hep izin ver"}, {"key":"4","label":"Projede bu işleme hep izin ver"}, {"key":"5","label":"Proje içinde tam yetki"}, {"key":"6","label":"Her yerde tam yetki (tehlikeli)"}, {"key":"7","label":"Reddet"}]}`. `default` is `"7"` when `internal` is false.
- Presence: clients pass `client=cli|web` on `/api/events`; the engine emits `clients` `{cli: int, web: int}` to the session on every connect/disconnect (and once right after `session` on connect).

Deprecated legacy endpoints (kept behind the same auth): `/api/status`, `/api/files`, `/api/file-content`,
`/api/chat`, `/api/pipeline/run` (SSE `pipeline_step`/`permission_request`/`pipeline_done`),
`/api/permission/respond`, `/api/sessions/switch`, `/api/sessions/new`, `POST /api/settings`, `/api/llm/complete`.
The old built-in HTML dashboard at `/` is removed.

Rules:
- One running pipeline per session. Coordinator messages while a run is active are queued
  as "additional instructions" (existing behaviour) — not a second run.
- Pipeline start options (folder, full autonomy, sandbox) are request fields; the engine
  never calls `input()`. All interactive questions become `permission.request` events.
- Permission requests time out after 10 min -> deny (`choice "7"`), emitting `permission.resolved` with `by: "timeout"`.
- The engine is the only writer of session/settings files while it runs.
- Process-global state (`config.get_output_dir()`, `session_manager.current_session`, `permission_manager`)
  means only ONE run can execute in the whole engine at a time (409 for any second run) and the
  active session cannot change while a run is active; the `running` flag in `/api/sessions` is per session.
- `log` events come from a stdout proxy bound to the run thread (ANSI stripped, line-buffered, `\r` progress lines
  collapsed); output still reaches the real stdout. `agent.token` is coalesced (~256 chars or ~150 ms).
- `sandbox: true` adds the `all` session grant (internal actions auto-allowed, like the CLI sandbox answer).
- Implementation notes: `file` also returns `size, truncated, binary`; settings GET also returns legacy extras.
  `clients` is also emitted once as an un-sequenced snapshot right after the connect `session` snapshot; real
  (sequenced) `clients` events follow each connect/disconnect that passed `client=cli|web`.
