# AI harness: what to port from Hermes Agent

Analysis of the Hermes Agent source (checkout `8fc0374447`, `~/.hermes/hermes-agent/`)
against the sHades AI harness as shipped in v0.36.27–0.36.32: micron chat pages
(`sHades.py:1285+`), per-viewer threads (`STORAGE/llm/<hash>.json`, `sHades.py:1326`),
the OpenAI-compatible endpoint proxy (base URL / model / system prompt / optional token
in `server_config`), and the client-side applet sandbox (`micron_applet_bridge_spec.md`,
wasmtime, v0).

Hermes paths below are relative to its repo root. sHades paths are repo-relative.

---

## 1. Skills — procedural memory as authored files

**Hermes:** `tools/skill_manager_tool.py`, `agent/skill_utils.py`,
`agent/skills_index_delta.py`, `tools/skills_guard.py`, `tools/skill_linter.py`.

- Format: `[category/]<skill>/SKILL.md` with YAML frontmatter (name, one-line
  description under a hard char limit) plus progressive-disclosure dirs
  (`references/ templates/ scripts/ assets/`) loaded only when explicitly viewed.
- Prompt economy: the system prompt carries only the **index** (name + description
  per skill); the full body loads on demand via a tool call. The index is
  delta-tracked so the prompt prefix stays stable for provider-side caching.
- Hygiene: format linter, credential guard (skills never carry secrets),
  provenance ledger, atomic batch edits.

**Port:** harness "playbooks" stored on the hub.

- Store `SKILL.md`-shaped files in the ai-harness site channel's storage tree
  (admin authors them like any site page; NOCASE name collision already solved by
  `ensure_channel`).
- System prompt gets the index only (name + description, capped); add a
  `fetch_skill(name)` harness tool that reads the file and returns the body as a
  tool result. Token cost scales with the catalog, not the bodies.
- Optional later: a micron "skills" listing page (fits the existing site-channel
  model; admins edit pages in place, re-seed never clobbers — same rule as the
  `ai-harness` seed).

## 2. Agent file — project/persona context with an injection scan

**Hermes:** `agent/prompt_builder.discover_context_files`,
`agent/context_file_sources.py`.

- A priority-ordered discovery walk (AGENTS.md directory chain, `.hermes.md`,
  `CLAUDE.md`, SOUL.md persona) feeds a `## label` section of the system prompt,
  with per-file char caps, chain caps, shadowing rules (higher-priority type
  wins), a containment check (refuse paths resolving outside the project), and a
  **prompt-injection scan**: non-user-authored files that match threat patterns
  are replaced with a BLOCKED marker; the user's own SOUL.md loads but is flagged.
- The manifest (`/context`) re-derives the same walk so the UI can show exactly
  what loaded, truncated, or was blocked — and cannot drift from the prompt.

**Port:** this is the highest-value, lowest-cost port, and the injection scan is
*more* important on sHades than on Hermes, because guild site content is
untrusted user text by design.

- Guild level: `AGENTS.md` at the site-channel root (admin-authored guild rules
  for the harness). Channel level: optional per-channel `AGENTS.md`.
- User level: `SOUL.md`-style persona stored per viewer hash next to the thread
  (`STORAGE/llm/<hash>.soul.md`), flagged-but-loaded semantics.
- Build one discovery walk with per-file caps + injection scan and reuse it for
  both the prompt section and a `/page/sHades/llm_config.mu` "what the harness
  sees" manifest — one walk, no drift.

## 3. Memory — curated snapshots + searchable history behind a provider seam

**Hermes:** `agent/memory_provider.py` (plugin ABC), `tools/memory_tool.py`,
`agent/memory_manager.py`, `persistence/conversation/search.py`.

- Two memory kinds, kept separate: **curated** (MEMORY.md = agent notes,
  USER.md = user profile) enters the system prompt as a **frozen snapshot** at
  session start; mid-session writes hit disk but never mutate the live prompt
  (prefix cache intact). **Episodic** (full transcripts) lives in SQLite+FTS5
  (`state.db`) with a fully specified search grammar: quoted phrases, AND/OR/NOT,
  `prefix*`, aggressive query sanitization, snippet markers, degraded-but-working
  routes when the index is unhealthy.
- The plugin ABC (`MemoryProvider`) is the seam: `initialize` /
  `system_prompt_block` / `prefetch` (background recall, cached) / `sync_turn` /
  `get_tool_schemas` / `handle_tool_call` / lifecycle hooks (`on_pre_compress`,
  `on_session_switch`, `on_memory_write` mirror). One provider active at a time;
  built-in sentinel values for "no plugin".

**Port:** three pieces, cheapest first.

1. **Curated memory now.** `STORAGE/llm/<hash>.memory.md` (facts about this
   user) + a guild-level `MEMORY.md`; both injected as a frozen snapshot when a
   thread starts. Add a `memory` harness tool (add/patch/remove + batch
   operations, try/finally restore discipline as in our tests) that writes
   through the hub. Snapshot semantics keep the upstream LLM cache usable across
   turns.
2. **History search now.** Harness transcripts belong in the guild DB as one
   table + FTS5 (the per-viewer JSON files stay as the live draft, exactly as
   today), with a `search_history` tool. Adopt Hermes' query sanitizer verbatim —
   its docstring in `persistence/conversation/search.py` is a complete spec.
3. **Provider seam cheap.** Define a minimal ABC (init / prefetch / sync_turn /
   tool schemas) even if the only implementation is the built-in store — the
   seam is trivial now and painful to retrofit once tools and prompts depend on
   a concrete store.

## 4. Providers — declarative profiles, not flags

**Hermes:** `providers/base.py` (`ProviderProfile`), `hermes_cli/providers.py`,
`hermes proxy`.

- One frozen dataclass per provider declares everything: `name`, `api_mode`,
  `base_url` / `models_url`, `auth_type` (api_key | oauth variants |
  external_process), `env_vars`, `supports_streaming`, `supports_health_check`,
  `supports_model_listing`, plus provider-owned auth hooks
  (`auth_handler`, `refresh_credential`) and error classification
  (`classify_api_error` feeding failover). The transport reads the profile
  instead of 20+ boolean flags; registration is plugin-based
  (`plugins/model-providers/`).
- `hermes proxy` exposes the configured provider as a local OpenAI-compatible
  endpoint — one core, many consumers.

**Port:** today's endpoint config (single base URL/model/system prompt/token in
`server_config`) is one hardcoded profile.

- Formalize a `llm_providers` table (or namespaced `llm.provider.<name>.*`
  server_config keys) with the declarative fields above: `base_url`, `models_url`
  (default `{base_url}/models`), `auth_type` (`api_key` | `none` for local
  llama.cpp), `model` default, `supports_streaming`.
- The settings page endpoint form becomes a profile editor + picker; **model
  listing** (`GET {models_url}`) replaces free-text model entry; **health check**
  powers a "test" button (skip the probe when `supports_health_check` is false).
- Later: multiple profiles with failover (`classify_api_error` → retry another
  profile). And invert `hermes proxy`: the hub's guild API can expose an
  OpenAI-compatible `/v1/chat/completions` route so external CLIs/IDEs use the
  guild's configured provider — the hub already holds the credential, clients
  hold guild identity instead of API keys.

## 5. Sandboxing — policy layer first, then WASI

**Hermes:** `tools/approval.py` and its leaves (`approval_detection`,
`approval_floors`, `approval_smart`, `approval_provenance`,
`approval_gateway_wait`), `hermes_cli/plugin_isolation.py`.

- Hermes sandboxes by **policy, not by process**: a layered gate (hardline /
  dangerous pattern detection → permanent allowlist & user deny rules → optional
  guardian-LLM verdict → human decision with per-session state, denial breaker,
  and provenance recording), plus plugin isolation modes (host vs refused).
  The pattern to copy is: static detection first, allowlist/deny floors second,
  human/LLM judgment last, and every decision leaves provenance.

**sHades baseline:** `micron_applet_bridge_spec.md` v0 already fixes the engine
side — wasmtime, no WASI, closed import allowlist (`env.render_runs` only),
fuel 1M / epoch 2s / memory cap, traps surfaced. The sandbox is the boundary;
the allowlist is the contract.

**Port, in the user's stated direction (Linux in WASM, client-side):**

1. **v1 — capability grants with Hermes-style floors.** The reserved
   `get_state` / `set_state` / `fetch_page` imports become signed, per-page
   grants. Before first use: a static import scan (sHades'
   `approval_detection` analog) and a user-visible approval prompt
   ("applet requests: read channel history — allow once / always / deny"),
   with the decision recorded as provenance in the audit log and a per-session
   denial breaker. No grant, no import — the allowlist stays closed.
2. **v2 — WASI as the "Linux in wasm" surface.** Add
   `wasi_snapshot_preview1` with a **preopened virtual root scoped to the
   applet's own storage** (per-page fd table, no host paths), stdio mapped to
   the page's render buffer, and keep fuel/epoch/memory exactly as v0. WASI's
   libc gives applets a Linux-like programming surface (files, clocks, random,
   args/env) without a kernel; the preopen IS the sandbox boundary, matching
   the v0 contract. Client runtime: wasmtime embedded in the Kivy client
   (Linux/Android), a wasm runtime shim for the web client.
   - Explicit trade-off: full Linux emulation in the browser (v86-style) buys
     arbitrary binaries at the cost of a shipped kernel image and much larger
     attack/testing surface; WASI gives the same "POSIX-ish applet" result with
     the sandbox still enforcing everything. Recommend WASI; keep v86 out of
     scope until an applet genuinely needs it.
3. Keep the v0 non-goals: no host environment access, no ambient network —
   everything sensitive rides a signed grant.

## 6. Also worth taking ("etc.")

- **Context compression** (`agent/trajectory_compressor.py`,
  `agent/context_compressor*.py`): harness threads grow unbounded; adopt
  threshold-triggered summarize-and-prune into a rolling summary block, with
  Hermes' v2 "checkpoint" idea (normalized evidence handed to the summarizer)
  as the quality bar.
- **Session persistence** (`state.db`, `sessions/*.jsonl`): one SQLite+FTS5
  store beats per-viewer JSON for recall, moderation, and analytics; the guild
  DB (`store.py`) already exists — use it.
- **Toolsets** (`toolsets.py`, `toolset_distributions.py`): surface-scoped tool
  catalogs — micron chat gets memory/skills/search; an API surface gets fewer.
  Mirror this when the tool count grows past ~6.
- **Cron** (`~/.hermes/cron`): scheduled harness jobs (nightly guild digest to
  an announce channel) on the hub's existing event loop, not a new scheduler.
- **Gateway shape**: the hub IS the gateway — one harness core serving micron
  chat, the guild API, and a future OpenAI-compatible route, the same
  one-core-many-surfaces split Hermes runs.

## Roadmap

| Stage | Scope | Depends on |
|---|---|---|
| 1 | AGENTS.md chain + injection scan; curated memory (frozen snapshot) + memory tool; transcripts → guild DB + FTS5 + search_history tool; provider profiles + health check + model listing | hub only, no client changes |
| 2 | Skills index + fetch_skill tool; context compression; toolset distribution | stage 1 |
| 3 | Applet bridge v1: signed capability grants, approval floors, provenance | applet bridge v0 spec |
| 4 | Applet bridge v2: WASI preopen sandbox (client-side "Linux in wasm") | stage 3, client runtime work |

Stage 1 is hub-only and directly testable with the existing batteries
(`test_llm_hub`, `test_llm_pages`, mesh integ).
