# AI harness stage 2: the remaining Hermes gaps

Continuation of `plan_ai.md` (which covered skills, context files, memory,
providers, and the sandbox — all shipped v0.36.27–0.36.57). This doc specs
what Hermes Agent still has that the #ai-harness does not, as of v0.36.58.
Hermes paths are relative to its repo root (checkout `~/.hermes/hermes-agent/`).

Already at parity — do NOT re-spec: streaming draft tail, cancel,
provider profiles + auth types, tools-refusing degrade-once, skills with a
prompt index + fetch_skill, user/guild memory injected each turn, guarded
context files (AGENTS.md/SOUL.md), rolling-summary compaction, FTS
search_history, durable transcripts + sessions, sandbox prompt/schema sync
pins, version-gated client sandbox, tool-result JSON law, prompt-injection
guards, token-scoped forms, rate budget.

Standing laws every stage below must keep:
- The HUB never executes model code. Hub-side tools may FETCH data the
  model asked for (stage 1) — that is the same trust level as the model's
  own provider HTTP — but code still only ever runs in the member's client
  sandbox.
- Tool results go through `_llm_tool_result_json` (valid JSON under
  `LLM_TOOL_RESULT_MAX`, field-wise shrink, never sliced text).
- Tool schemas keep `required` INSIDE `parameters` (the whole tools array
  can be dropped by a picky server otherwise); command form and raw-program
  form stay separate tools.
- New API routes carry the `wrap_json_api` six-argument signature (the RNS
  arity law) — pinned, not assumed.
- Every stage lands with version lockstep (buildozer.spec +
  SERVER_VERSION + APP_VERSION) and battery pins per the fake-endpoint
  recipe in `references/llm-harness-testing.md`.

---

## 1. Web access — hub-side fetch, guarded like everything else

**Hermes:** `tools/web_tools.py`, `web_tools_extract.py`,
`web_tools_truncate.py`, `web_tools_rescue.py`, `web_result_cache.py`,
`website_policy.py` (fetch URL → clean text, PDFs, with truncation,
retry/rescue, and a per-site cache).

**Design (decided):**
- Hub-side execution. The client sandbox stays network-free BY DESIGN
  (spec section 12); breaking that to get web access would trade the
  strongest guarantee the sandbox has for one feature. The hub already
  speaks HTTP for providers; a fetch tool is the same trust level.
- Two tools: `web_fetch {url}` → `{ok, title, text, final_url, status}`;
  `web_search {query, n}` → `{ok, hits: [{title, url, snippet}]}`. Search
  requires a configured search API (SearXNG/Brave-style: base_url + key in
  server_config, the provider-profile pattern); `web_fetch` works keyless.
  Without a search key the tool returns a clean "not configured" result —
  the model is never silent about why.
- **The guard is the feature.** New `llm_guard.web_guard(url)`:
  scheme http/https only; resolve and reject loopback/RFC1918/link-local/
  multicast and literal IPs in those ranges (SSRF — the model must not be
  able to reach the hub's own RNS ports, the provider endpoint's admin
  panel, or the member's LAN); every redirect hop re-validated; response
  cap 256 KB, content-type text/html + text/* (+ JSON); HTML → text
  (strip tags/scripts/styles, collapse whitespace) — the minimal port of
  `web_tools_extract`; PDFs are OUT of stage 1 (return a clean
  "binary content skipped" result rather than garbage).
- Budgets: a separate `rate_ok(viewer, "_web")` counter so heavy fetches
  cannot starve chat sends; a small hub-side LRU result cache (URL + day
  key, the `web_result_cache` idea) so re-fetches in one conversation are
  polite and fast.
- Tool result shrink rides `_llm_tool_result_json` — a 256 KB page arrives
  as a valid ~2.4 KB head + marker, never broken JSON.

**Failure modes:** blocked host → `{ok: false, error: "blocked host
(reason)"}`; page too large → head + marker; non-HTML → clean skip;
endpoint down → `ok: false`. The model sees WHY in every case.

**Battery pins:** fake HTTP server (the test_llm_harness recipe) —
fetch returns extracted text; `http://127.0.0.1/` and `http://10.0.0.1/`
blocked; a redirect to a private IP blocked; oversized body → marker,
valid JSON; search without a key → clean "not configured"; rate counter
refuses the 11th fetch in the window; schema-shape pin.

**Files:** `sHades.py` (tools + dispatch + rate), `llm_guard.py`
(web_guard), `tests/test_llm_web.py` (new). Size: M.

---

## 2. Vision — chat attachments into the model's context

**Hermes:** multimodal message conversion (`agent/anthropic_message_convert.py`,
`agent/conversation_compression_image_shrink.py` — images ride as content
parts and are shrunk/evicted under context pressure).

**Design (decided):**
- Members already attach images to chat messages; the harness send form
  gains the same attachments. Image-mime attachments (png/jpg/webp/gif,
  cap 2 per harness turn, 300 KB each — the blob store already caps at
  10 MB, the harness is stricter) become multimodal content parts at
  REQUEST time: `[{type: "text", ...}, {type: "image_url",
  image_url: {url: "data:<mime>;base64,..."}}]`.
- Parts are built from the attachment store at call time — the thread file
  keeps the blob REFERENCE, not the base64 (a data URL in the thread would
  bloat every later request and the compaction summary).
- Degrade-once, mirroring the tools fallback: a vision-incapable endpoint
  400s the parts → strip to text-only, resend once, and tell the member
  the model could not see the image (`LLM_VISION_STATE`, same shape as
  `LLM_TOOLS_STATE`, shown on the status page).
- Guards: caption/adjacent text passes the existing llm_guard scan; the
  system prompt notes images are UNTRUSTED content (a screenshot can carry
  instructions — the injection rules apply to what the model reads, not
  just to page text).

**Battery pins:** fake endpoint captures the request body — parts shape
correct, caps enforced (3rd image refused, oversize refused), non-vision
400 → one text-only retry + status flag, thread keeps the reference not
the base64.

**Files:** `sHades.py` (send form, message assembly, state), blob store
reuse, `tests/test_llm_vision.py` (new). Size: M.

---

## 3. Background jobs — the sandbox learns to not block

**Hermes:** `tools/terminal_tool_background.py`,
`tools/process_manage_tool.py`, `agent/process_registry*.py` (start
without waiting, notify on exit, poll, kill, stdin).

**Design (decided):**
- `sandbox_exec` gains `background: true` (v1: one running background job
  per viewer; a second → clean refusal). The hub registers a JOB
  (`LLM_JOBS[viewer]`: id, req payload, status), relays it with
  `kind: "bg"` and a LONGER client budget (10 min wall, fuel 500M — the
  box root persists, so a long build or a batch is meaningful), and the
  TOOL RESULT returns immediately: `{ok: true, job_id}`. The model keeps
  working; the job does not hold the turn.
- The client posts progress lines and the final result through the
  EXISTING `sandbox_progress` / `sandbox_result` endpoints, tagged with
  the job id. Progress lands in the harness thread as notes (the same
  path the model already reads next turn); the final result is appended
  and flagged `[job <id> finished, exit N]`.
- The model polls/kills with a new `jobs` tool: `{action: "status"|"kill",
  id}` → status (running/finished/failed + last output ring, capped 32 KB)
  or kill (client-side epoch stop + process kill).
- Version gate: `LLM_BG_MIN_CLIENT_VERSION` — an old client answers the
  bg request as a normal bounded run or refuses; the tool result tells the
  model the member's build cannot background (the LLM_CLIENT_VERS pattern).
- Stale jobs: client offline mid-job → the hub marks the job stale after
  the progress-idle timeout; the next attach reports it. No hub-side
  execution ever happens.

**Battery pins:** bg exec → immediate job_id tool result; progress notes
reach the thread; poll returns the ring; kill stops it; second bg refused;
old-client gate refusal; stale marking.

**Files:** `sHades.py` (jobs, tools, relay tag), `client_toolbox.py`
(client-side bg runner + kill), `client_sandbox.py` (bg budgets),
`tests/test_llm_jobs.py` (new, fake-client recipe). Size: M-L.

---

## 4. Delegation — a nested loop for heavy subtasks

**Hermes:** `tools/delegate_task_tool.py`, `agent/delegation_*.py`
(isolated subagent conversations with their own context, provider pinning,
output schemas, summaries returned to the parent).

**Design (decided):**
- One new tool: `delegate {prompt}`. It runs a nested `generate()` for a
  FRESH thread containing only: the guild system prompt, a one-line
  sub-agent frame ("You are a sub-agent. Do the task; your final message
  is the deliverable"), and the prompt. NO memory snapshot, NO SOUL.md,
  NO earlier conversation (containment — a delegate must not inherit or
  leak the member's context unless the parent chose to put it in the
  prompt), skills index allowed (fetch_skill works — the sandbox tools
  work too, they relay on the same viewer's client).
- Caps: depth 1 (a delegate cannot call delegate — clean refusal),
  `LLM_DELEGATE_MAX_ITERS = 3` tool iterations, the same `_llm` rate
  budget, result shrunk through `_llm_tool_result_json`.
- The parent's draft shows `[delegate: running]`; parent cancel kills the
  nested loop (a shared cancel check between iterations).
- Failure modes: cap reached → partial + marker; provider error →
  `{ok: false, error}`; sandbox unreachable inside the delegate → the
  normal clean sandbox failure.

**Battery pins:** fake endpoint — the delegate's request carries the
sub-agent frame and NOT the member's SOUL/memory; the parent's tool result
carries the delegate's final answer; nested delegate refused; parent
cancel stops the child; iteration cap produces the marker.

**Files:** `sHades.py` (tool + nested loop entry), `tests/test_llm_delegate.py`
(new). Size: M.

---

## 5. Persistent code kernel — state that survives between calls

**Hermes:** `tools/code_execution_tool.py`, `agent/code_kernel.py`,
`code_execution_lifecycle.py` (a live interpreter session; variables
persist across calls; explicit lifecycle).

**Design (decided):**
- Client-side only: `sandbox_exec {cmd: "python", args: [...],
  kernel: true}` keeps ONE long-lived MicroPython module instance per box
  (the client retains the wasm instance + store instead of tearing it down
  after `_execute`). Subsequent `kernel: true` calls feed the resident
  interpreter and read to a sentinel; a `kernel: "reset"` call drops it.
- The box root already persists files; the kernel adds IN-PROCESS state
  (imports, big parsed data, trained-once dicts) so the model stops
  re-deriving work every call.
- Budgets: the resident instance inherits the box's fuel/epoch per EXEC
  (each kernel call is still bounded); idle kill after 10 minutes
  (client-side timer); navigation closes the box → kernel dies (the
  existing close path).
- Version gate `LLM_KERNEL_MIN_CLIENT_VERSION`; kernel:false stays the
  default (stateless runs remain the safe path).
- Failure modes: a crashed kernel resets transparently and the result
  says so (`kernel reset: <error>`); idle kill mid-call → normal trap
  result.

**Battery pins:** two kernel calls share a variable; kernel:false stays
fresh; reset works; navigation kills the kernel; version gate.

**Files:** `client_sandbox.py` (retained instance, sentinel protocol),
`client_toolbox.py` (relay flag), `sHades.py` (schema + gate),
`tests/test_sandbox_roundtrip.py` (new section). Size: M-L.

---

## 6. Mid-turn steering — the member redirects while the model works

**Hermes:** the out-of-band user message between tool results (steering is
delivered mid-loop, not queued until the turn ends).

**Design (decided):**
- A token-scoped page action (`llmsteer:`, same form-token pattern) that
  appends to `state["steer"]` (cap 3 per turn). The loop reads and CLEARS
  it before each provider call after the first: each entry becomes a
  user-role message `"[member steering mid-turn]: ..."` appended to
  `messages`, and the loop continues — the model adapts instead of the
  member having to cancel and restart.
- The draft shows `[steered: <first 60 chars>]` so the member sees it
  landed. Cancel still works; steering an idle (non-busy) harness returns
  the normal "not running" refusal.

**Battery pins:** steer between fake iterations appears in the next
request body and is cleared; cap enforced; idle steer refused; token
scope (stale token refused).

**Files:** `sHades.py` (action + loop hook), `tests/test_llm_harness.py`
(new section). Size: S.

---

## 7. Scheduled tasks — prompts that run when the member returns

**Hermes:** `tools/cronjob_tools.py` (recurring/one-off jobs, edit/run,
results delivered back).

**Design (decided):**
- Hub-side `llm_schedule` table (viewer, prompt, due_at, repeat_s or
  one-shot, status). Two ways in: the model books via a `schedule` tool;
  the member books via a page action. A hub daemon tick (the existing
  keeper-thread pattern) checks due entries.
- The architectural inversion is the design: execution is client-side, so
  a due task runs ONLY when the member's client is attached (subscription
  present — the presence bind already detects attach). If attached: run
  `generate()` with the queued prompt now. If offline: mark "queued —
  runs when you next open the harness", run on next attach.
- Results land in the thread and a push note on the channel stream.
- Guards: max 5 pending per viewer, min interval 60 s, prompts pass
  llm_guard, scheduled runs cannot delegate or background (v1), a run
  counts against the member's `_llm` rate budget (deferred, not dropped,
  when the budget is exhausted).

**Battery pins:** due + attached → runs with the queued prompt; offline →
queued, runs on attach; caps; stale-token booking refused; guard-blocked
prompt refused at booking.

**Files:** `sHades.py` (table, tool, daemon tick, attach hook),
`store.py` (table), `tests/test_llm_schedule.py` (new). Size: M-L.

---

## 8. Small ports (each a one-battery stage, in rough order of value)

- **Structured output:** pass `response_format: {type: "json_schema", ...}`
  through on a `respond_json` tool-adjacent call (provider-permitting);
  degrade-once like tools. Size: S.
- **In-session task list:** a per-viewer checklist file (the memory path
  pattern) with a `tasks` tool (add/done/list) and a prompt block — the
  todo_list idea. Size: S.
- **Parallel same-turn tool execution:** the loop already ASSEMBLES
  multiple tool_calls; running them CONCURRENTLY is safe only for
  independent tools (memory/search) and racy for the box — v1 keeps
  sequential, documents why in the schema descriptions. Size: S (doc).
- **TTS:** Hermes speaks; sHades has member voice but no model-speech
  endpoint and no TTS provider seam. Out of scope until a provider
  pattern exists for it. Size: n/a.

## Roadmap

Order (value per effort, per the analysis that produced this doc):
1 → 2 → 3 → 4 → 5 → 6 → 7 → 8. Stages 1, 4, 6, 7 are hub-side only;
2 needs vision-capable providers; 3 and 5 are client-side and land with
version gates (`LLM_BG_MIN_CLIENT_VERSION`, `LLM_KERNEL_MIN_CLIENT_VERSION`)
so mixed-fleet members get clean refusals instead of silence — the same
rule that made the sandbox shippable.
