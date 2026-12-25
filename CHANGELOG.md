# Changelog

All notable changes to **hypermnesic** (the engine) are recorded here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the project is
pre-1.0, so it uses `0.x` semantics — any release may carry breaking changes while the
kernel stabilizes.

`pyproject.toml` `[project].version` is the single source of truth for the version;
the plugin manifests and `src/hypermnesic/__init__.__version__` are kept in lockstep
by the CI version-consistency gate (`scripts/check_version_consistency.py`).

The Obsidian companion (`obsidian-plugin/`, shipped as a separate repository) carries
its own changelog and version.

## [Unreleased]

### Added
- **Index hygiene: one admission rule, reconciled projection, authority tiers (LS-4167,
  2026-11-18).** Every index lane (full build, delta replay, replica catch-up, convergence,
  the authoring overlay, the dense drain and the synchronous write projection) now reads the
  same eligible path set: tracked stage-0 regular Markdown, not denied by root/nested
  `.gitignore` rules under Git semantics (a tracked-but-ignored file is excluded too),
  outside the hard-skip directories, never a symlink/gitlink or below one. Git's own matcher
  does the ignore evaluation — no new dependency, one batched NUL-delimited call per pass —
  with a private scratch Git directory for pinned commits and non-Git corpora. Untracked
  drafts are not indexed (stage for an authoring-host lexical preview, commit for
  replica/dense recall). Every successful pass reconciles the union of `chunks.path` and
  `docs.path` against that set, removing `chunks`/`docs`/FTS/`vec_chunks`/`vec_docs` rows in
  one SQLite transaction — at unchanged `HEAD` too, so a `.gitignore` edit needs no Markdown
  diff; a failed enumeration or committed read is retryable, never prunes and never publishes
  a checkpoint. Default retrieval now stably partitions candidates by authority *before*
  content dedup: `_archive/`, `jude-scratch/`, the named review/snapshot subtrees, root
  `reports/`/`state/` and any `openwiki/` are secondary, fill positions 4+ only after three
  primary hits, and never pad a one/two-primary result. RRF weights, `k0`, candidate budget
  and recency are untouched. Adds the opt-in operator-only G4 gate
  `scripts/check_index_hygiene.py` (read-only source snapshot, scratch-clone rebuild,
  census + three-arm five-query replay; paid, owner-granted).
- **Optional spend envelope on the one embedding provider seam (LS-4075, 2026-11-11).**
  Set `HYPERMNESIC_SPEND_ENVELOPE` to an **existing** state file and every physical
  embeddings request — CLI, `serve`, the cloud lane, convergence-driven reads, the
  scheduled/manual drain and the startup smoke check — must first append a durable,
  non-renewing **reservation** to it, under one adjacent `<state>.lock` that spans read →
  validate → append → atomic fsync'd write, so independent processes cannot oversubscribe
  the same ceiling. The bound is the published rate for the pinned model
  (`text-embedding-3-large`: 0.13 USD/1M tokens) on a pessimistic token bound —
  `ceil((utf8_bytes + inputs) * 13 / 100)` micro-USD per physical request — and it is never
  refunded on success, provider failure, crash or unknown outcome: a reserve that bounds
  exposure, not an invoice. `limit_micro_usd` is a whole-outcome maximum (never per day, per
  process or per run) and the cumulative total is always derived from the `reservations`
  list. The state holds counters only (no input text, no credential), must be owner-owned
  and not group/other-writable, is never auto-created or reset, and refuses `expired`,
  `exhausted`, `locked`, `missing`, `corrupt`, type/range-invalid, structurally-full and
  unapproved-model states **before any SDK I/O** with a classified `spend_envelope_*` reason —
  never reported as a 429. A set-but-empty or relative value is a refusal too, never a silent
  disable, so a bare `HYPERMNESIC_SPEND_ENVELOPE=` line cannot leave the process spending
  uncapped. In that mode the SDK's own retries are `0` and the client is rebuilt from the same
  decision point as the reservation, so every physical attempt (including the adaptive drain's
  own 429 retry) reserves separately. Unset, behavior is unchanged.
  Dense refusals degrade reads to lexical/graph (`degraded_reason` is the envelope reason).
- **Bounded, paced, resumable dense drain with one honest report (LS-4075, 2026-11-11).**
  `hypermnesic embed --batch 32 --budget 32` now caps **both** lanes at 32 successful
  inputs per pass (chunk vectors and doc-surface vectors), commits every successful
  adaptive subrequest immediately through the existing write paths, and resumes only what
  is still missing — a later failure can no longer discard paid vectors. `--json` emits one
  validated report on success, clean no-op, lock deferral and caught failure: `status`
  (`complete`/`noop`/`budget_partial`/`lock_busy`/`failed`), actual per-lane counters,
  `effective_batch`, `rate_limit_retries`, `stale_left`, `docs_stale_left`, `reason`,
  sanitized `provider_code`/`provider_type` (reported provider metadata, bounded and
  allowlisted — never a raw body, input text or secret) and `account_state: unverified`.
  Budget exhaustion and clean deferrals exit 0 with distinguishable non-completion statuses;
  an unrecovered one-input 429 — quota-coded or unknown — exits 1 with the real partial
  progress, and an invalid report is itself a nonzero reporting failure. The non-JSON
  rate-limited stderr line and exit behavior are unchanged. The public convergence budget
  drops to the same 32 inputs per lane (`CONVERGE_EMBED_BUDGET`), so a question is never
  preceded by a 128-input bulk burst. Bulk dense work (full isolated rebuild, direct
  `build_index`, CLI `index`/`init`/`reindex`, scheduled/CLI drain, convergence and
  `catch_up` replay) now shares one non-blocking `.hypermnesic/dense-maintenance.lock`;
  contention returns a named deferral with zero paid calls while narrow `commit_note`
  writes and atomic swap/reopen behavior stay untouched. Convergence and `catch_up`
  replay preserve their lexical delta on dense-maintenance contention and expose
  `dense_deferred`; a held `index.lock` (drain/build) yields a named deferral rather than
  raising into the local-proof read path. The MCP `search` payload carries
  `dense_deferred`/`dense_deferred_reason` so a deferred dense pass is never mistaken for
  full dense coverage. The redundant pre-lock startup
  smoke was removed, so a zero-work pass makes zero provider calls. The candidate also
  carries the installed main-branch `.worktrees` index exclusion (PR120), re-integrated by
  merge.
- **Adaptive embedding drain, `--batch`, and a retryable rate-limit surface (LS-4058, 2026-11-07).**
  A dense drain that answers a provider 429 — including `insufficient_quota` /
  `credit_balance_exhausted`, which the provider reuses for rate pressure — now halves the
  request batch (128 → 64 → … → 1), re-chunks the pending texts, backs off 0.25 / 0.5 / 1 s,
  clears the embedder cooldown for that one retry, and keeps the winning size for the rest
  of the run; only a one-input request that still 429s fails, leaving the cooldown armed for
  later read-path callers. `hypermnesic embed` and `hypermnesic converge` take `--batch N`
  (default 128, `N >= 1`) and report `effective_batch` and `rate_limit_retries` in `--json`
  (`embed --json` also reports `stale_left`), so one `hypermnesic embed <vault> --json` run
  drains a backlog and ends `stale_left: 0`. A rate-limited or cooled-down `embed` failure
  now prints one plain retryable stderr line and exits 1 instead of a traceback echoing the
  provider's "no credits" text as fact. `converge` still degrades to lexical
  (`degraded_reason: "rate_limited"`) and never raises on the read path.

### Fixed
- **Re-chunking a document preserves the dense vectors of its unchanged chunks
  (LS-4075, 2026-11-13).** `Index.upsert_lexical` now matches old and new chunks by
  `(heading, text)` and carries the stored float32 vector over to the new row, so an edit
  only leaves the new/changed chunks stale: appending a few lines to an 877-chunk log no
  longer drops all 877 vectors and resets a paced dense drain. Removed chunks drop with
  their vectors; the doc-surface vector is still invalidated so the bounded drain
  refreshes it. No schema change.
- **Worktree checkouts no longer enter the read index.** `.worktrees/` holds git
  checkouts of the same vault, so every note there was a stale duplicate: on the
  owner's brain repo they were 46% of indexed documents and outranked the canonical
  page. `.worktrees` joins the skip dirs (`.git`, `.hypermnesic`, `node_modules`,
  `__pycache__`, `.obsidian`); a reindex drops the copies already recorded.

## [0.3.3] - 2026-12-24

### Fixed
- **`converge` replays the whole delta at landing time (LS-4758, 2026-12-24).**
  `hypermnesic converge <repo>` is the landing-time catch-up, not a read path, so it no
  longer inherits the read-triggered 200-file inline guard (`CONVERGE_MAX_DELTA_FILES`):
  it replays however large the `checkpoint..HEAD` Markdown delta is in one lexical pass,
  while the dense fill stays bounded (`CONVERGE_EMBED_BUDGET`). Reads keep the guard.
  The managed post-merge hook now runs `converge <repo> --now`, so a large landing
  catches the index up to `HEAD` without a paid full reindex.

## [0.3.2] - 2026-12-10

### Added
- **Spend envelope resolves from the repo `.env` (LS-4554, 2026-12-10).**
  `HYPERMNESIC_SPEND_ENVELOPE` now resolves from the process environment first, else from the
  same `.env` the API key lookup reads (`<repo>/.env` when a repo is given, else the cwd
  `.env`), so a caller started with no envelope variable still reserves against the one
  envelope. A present-but-blank `.env` line is armed and refuses, exactly like a blank
  process variable. Absent everywhere, behavior is unchanged.

## [0.3.1] - 2026-12-02

### Fixed
- **A merge inside a linked worktree no longer advances the canonical index
  checkpoint (LS-4451).** Git exports `GIT_DIR` (the worktree's gitdir) to hooks
  run from that worktree; every `git -C <repo>` in `index`, `ingest` and `doctor`
  inherited it and read the WORKTREE's HEAD and index, so `converge` wrote a lane
  commit as `meta.checkpoint_sha` of the canonical index and the strict freshness
  sensor then reported `VAULT_RECALL_GRAPH_INVALID` for every tick until the next
  canonical convergence. Every git spawn now runs with `GIT_DIR`, `GIT_WORK_TREE`
  and `GIT_INDEX_FILE` stripped (`_gitenv.clean_env`), `doctor` reuses
  `index._git_head` instead of its own copy, and the generated `post-merge` block
  is prefixed with `env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE` so an older
  wheel is covered too. Checkpoint and freshness sensor semantics are unchanged.

## [0.3.0] - 2026-09-23

> A 0.2.2 release was prepared on 2026-08-17 but never tagged or published;
> its entries ship here.

### Added
- **CLI `commit-note --commit` lands real guarded writes.** The command stays a dry-run
  preview by default; `--commit` runs the full `commit_note` path (guard → diff-or-die
  gate → single-path git commit + push; the index follows as a projection), so agent
  writers no longer hand-roll raw multi-file commits. `--json` now reports `new_sha`.

### Changed
- **Cloud access tokens now last 48 hours by default (LS-2728).** The previous 1h
  TTL 401'd overnight-idle clients. `mcp-remote@0.1.38` treats that 401 as "wipe
  credentials and open a browser" instead of calling `exchange_refresh_token`, so
  Grok's stdio connector hung until `-32001`. Refresh is still 30 days; code and
  pending TTLs are unchanged. Override with `HYPERMNESIC_TOKEN_TTL_SECONDS` or
  `serve-cloud` / `setup --token-ttl`. This does not fix the client 401-wipe bug;
  it keeps overnight idle off that path. Existing units that bake `--token-ttl
  3600` must be updated after deploy.
- Host-root `/.well-known/oauth-authorization-server` (no `/mcp`) still 404s on
  the public Funnel. `mcp-remote@0.1.38` looks there first, then `finishAuth` /
  `executeTokenRequest` dies without `token_endpoint`. The engine already serves
  that document on loopback; exposing it is a Funnel follow-up (honcho
  co-tenant), not an app-route gap.

### Fixed
- **The MCP `commit_note` tool returns a clean refusal for gate input-shape errors**
  (e.g. `set_fields` on a note with no frontmatter) instead of a raw
  "Error executing tool" traceback.

## [0.2.1] - 2026-08-07

### Fixed
- **A fresh `uv tool install hypermnesic` no longer installs a server that cannot
  start (LS-2550).** Runtime dependencies were declared without upper bounds, so a
  clean resolve took `mcp` 2.0.0 — which removed `mcp.server.fastmcp`, imported at
  module level by `mcp_server.py` — and every new install crash-looped on
  `ModuleNotFoundError`. `uv.lock` hid this from the whole test suite because it is
  not shipped in the wheel or sdist, so it protects this repository and no user.
  All four runtime dependencies are now bounded below their next untested major.
- A `fresh-install` CI job builds the wheel, installs it into a clean environment
  **outside the lockfile**, and starts the server — the only gate that sees what a
  user actually gets. `tests/test_dependency_bounds.py` is the cheap local half: it
  fails as soon as a runtime dependency loses its upper bound, without waiting for
  that dependency to publish a breaking major.
- CI now also runs on pushes to `dev`, not only `main`.

### Added
- The release workflow now creates the **GitHub Release** after a successful PyPI
  publish, with notes built from this file's section for the tag
  (`scripts/changelog_section.py`) and the built sdist + wheel attached. Previously
  `release.yml` published to PyPI only, so `v0.1.0` was the newest GitHub Release
  while newer versions shipped — and the changelog never surfaced on the releases
  page. A missing or empty changelog section now fails the job rather than
  announcing a release with empty notes.

## [0.2.0] - 2026-08-06

### Added
- Repository social-preview asset for the public GitHub presentation.
- Directory-submission prep for the official MCP Registry, awesome-mcp-servers, and
  Obsidian community plugin directory.
- PyPI publication decision memo for the one-command install gate.
- PyPI Trusted-Publishing release workflow (`.github/workflows/release.yml`): OIDC,
  no stored API token, triggered on `v*.*.*` tags or manual dispatch — enables
  `uv tool install hypermnesic` once the project's trusted publisher is configured
  and `0.1.0` is published.
- Launch-week first-contact response SLO checklist and baseline.
- Reusable template row in the remote-client smoke checklist for onboarding an additional
  MCP-capable client (read-output secrecy, write/protected-path behavior, revocation/reconnect),
  marked not-yet-run until real evidence exists.
- Launch narrative and channel-specific post drafts tied to readiness evidence.
- Launch sequencing plan and public-launch retro template.
- GitHub Discussions welcome and public roadmap prep for the contribution funnel.
- Live GitHub Discussions links in README/docs for the welcome thread and public roadmap.
- **Launch demo assets (`media/`)**: a receipts-first promotion set. The README now leads
  (above the fold) with the hero "receipt loop" GIF — an agent writes a memory through the
  real MCP `commit_note` tool, `git log` shows the real commit, and a fresh session recalls
  and cites it — and the `## Benchmarks` section embeds a committed LongMemEval chart
  (judge-axis labeled, numbers from `harness/BENCHMARKS.md`). Engine `.tape` sources + a
  loopback MCP-client helper, a benchmark SVG, a connector montage, per-community carousels,
  and a companion PKM fixture vault + recording setup live under `media/`, run against
  disposable fixture vaults with a fixed committer identity, and pass a two-gate leak check:
  the automatic text scan (`scripts/preflight_public_scan.py`, now also catching macOS
  `/Users/` and `/var/folders/` paths) plus a manual frame-review checklist
  (`docs/guides/demo-asset-frame-review-checklist.md`) with a sign-off log (`media/.review-log.md`).
- **Flagged binary captures (LS-1778)**: the demo set's deliberately-flagged binary renders,
  now captured, frame-reviewed, and signed off `pass` in `media/.review-log.md` — the Claude Code
  client GIF (live TUI → MCP → a real `commit_note`), the companion read-only-proof composite, the
  live-graph companion-hero GIF, the Obsidian marketplace stills + `demo.gif` (in the separate
  companion repo), and the r/ObsidianMD `obsidianmd-still.png`; plus
  `media/companion/capture-obsidian-stills.sh` (reproducible Obsidian-CLI capture, TCC-free via
  `dev:screenshot`). Re-rendered the hero + index-recovery GIFs to fix a hidden-setup leak
  (`clear` is a no-op in VHS's headless terminal).
- MCP `read_note(path)` read tool — fetches a located note's full markdown content by
  repo-relative path, bounded to indexed notes (a `../` traversal, an absolute path, or a
  non-note file returns `found: false` with `content: null`, never an out-of-vault read).
- `glama.json` server-metadata file (maintainers) for the Glama MCP directory.

### Changed
- GitHub repository description and topics were applied for the public release presentation pass.
- Directory-submission prep now reflects the current MCP Registry schema constraint,
  the open awesome-mcp-servers PR, and the Obsidian PR permission handoff.
- README and getting-started quickstart now install from PyPI (`uv tool install hypermnesic`)
  instead of a clone / git URL, now that `0.1.0` is published to PyPI.
- README header shows a PyPI version badge (replacing the git-tag version badge); added PyPI
  Trove classifiers to `pyproject.toml` (Intended Audience, Python 3.11–3.13, AI / indexing
  topics) for richer project metadata and a Python-versions badge from the next release.
- `search` and `hypermnesic_search` MCP tool descriptions are now full, self-describing
  definitions (retrieval model, return shape, and when to use each) rather than one-line stubs,
  raising the Glama Tool Definition Quality Score; `hypermnesic_search` now states it is the
  prefixed alias of `search`. A connector-quality test guards against regressing to terse
  descriptions.
- Every MCP tool parameter now carries a schema description (previously 0% coverage), so clients
  and directory scorers see documented inputs — addressing the Glama TDQS "Parameters" dimension
  across all read tools and the gated `commit_note` write tool.
- README rewritten to lead with the use case and an unequivocal USP. A scenario-led hero
  ("One brain. Every AI. Yours.") opens above the receipt GIF; a new "Why it compounds" section
  pairs the Capture → Curate → Recall → Compound flywheel illustration (`media/engine/flywheel.jpg`)
  with the shared-brain argument; a "One endpoint, every client" section reuses the connector
  montage; and an honest "How it's different" comparison (mem0/Zep, Hindsight, Honcho, a
  database-backed brain) links `docs/why-hypermnesic.md`. The quick-start, how-it-works, and
  benchmark reference depth is preserved below the narrative.
- `docs/why-hypermnesic.md` gains `vs. Hindsight` (own vector store; higher LongMemEval on a more
  lenient judge axis) and `vs. Honcho` (complementary behavioural layer) entries.

### Fixed
- **A reindex no longer strands long-lived readers (LS-2539).** `reindex_isolated`
  installs the rebuilt index with `os.replace`; a process that had already opened the
  database kept its connection on the unlinked inode, so reads silently served a frozen
  snapshot while writes failed with `attempt to write a readonly database`. On a
  long-running MCP server that meant recall answering confidently from a stale index with
  nothing to signal the drift. `Index` now records the file's `(st_dev, st_ino)` and
  reopens when the path resolves to a different file — a missing file (an in-flight
  rebuild) and an open transaction are deliberately not treated as swaps.
- **`commit_note` and `rename_note` no longer report a landed commit as a failure.** The
  index projection runs after the git commit and push, where raising told the caller
  nothing had been written — so an agent would write the same note again elsewhere, and
  the audit entry for a real git write was skipped. An index failure past that point is
  now a degraded success: the SHA reaches the caller, the audit entry is still appended,
  and the new `index_degraded` / `degraded_reason` fields on the `commit_note` MCP output
  say what happened. Guard refusals are unchanged and still return `committed: false` —
  a refusal wrote nothing, which is a different outcome.
- README: removed a duplicated hero "receipt loop" GIF (embedded twice after the launch-assets
  merge) and activated the previously bare Docs-section links
  (`docs/unified-oauth-mcp-deploy-runbook.md`, `plugin/README.md`, `docs/plans/`,
  `docs/threat-model-commit-note.md`, the write-anywhere security review, and
  `implementation-notes.md`).

## [0.1.0] — 2026-06-14

First-class product track and public-launch readiness. Adds the community-health and
technical-reference documents (CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, ARCHITECTURE,
references, guides, glossary, GitHub templates), reconciles doc↔code drift from the
0.0.5 PR set, and stages the AGPL-3.0 license + public-flip runbook under
`docs/launch/` without flipping the live license or repository visibility.

### Added
- **`hypermnesic local-proof`**: a local-first value proof that validates or creates a
  git-backed markdown vault, projects committed files into the disposable index, retrieves
  a natural-language question with the repo-relative source path, explains lexical-only
  degradation in product language, and shows a `commit_note` dry-run diff without creating
  a write commit.
- **`hypermnesic doctor` / `hypermnesic status`**: non-mutating setup diagnostics for local
  index health, remote reach, OAuth discovery, auth challenge, write availability, and
  client-specific next actions, with JSON output for agents and CI.
- **`hypermnesic memory`**: an owner memory-control command group for listing and
  inspecting remembered files, exporting markdown with provenance, previewing and applying
  git-backed forget/delete, reverting safe recent single-file writes, viewing
  summary-only audit/refusal history, and answering what agents may write.
- **`hypermnesic clients`**: an owner client-control command group for listing secret-free
  OAuth grant metadata and previewing/applying grant revocation without exposing bearer
  tokens, refresh tokens, approval credentials, or client secrets.
- **Plugin hook status/test recall**: the Claude Code / Codex auto-recall hook now records
  non-secret outcome status out-of-band, supports host-specific disable controls, and ships a
  helper script for `status` and bounded `test-recall` diagnosis without exposing prompts,
  endpoint URLs, tokens, headers, or raw large snippets.
- **`hypermnesic daily-review`**: a review-gated daily workflow dashboard proposal that composes
  capture backlog, recent writes, generated surfaces, recall guidance, degraded/offline notes, and
  cleanup next actions without moving, deleting, or rewriting source notes.
- **Product readiness proof**: a deterministic `scripts/product_smoke.py` loop, offline
  remote-client contract tests, a remote-client smoke checklist, and a first-class product
  readiness checklist that separate benchmark quality from setup/control/client operability.
- **Hermes Agent CLI plugin pack:** added a Hermes-specific `plugin/hermes/` package
  that registers a namespaced hypermnesic memory skill, includes an optional flat skill
  export, and can opt into bounded `pre_llm_call` recall through the local
  `hypermnesic` CLI. This is distinct from the Claude Code / Codex MCP plugin pack.
- **Default client scope controls:** `serve-cloud` and `setup` now support
  `--default-client-scopes read write`, plus
  `HYPERMNESIC_DEFAULT_CLIENT_SCOPES=read,write`, so operators can make newly registered
  clients request both read and write on the first consent screen.
- **Dense diagnostic live check:** `hypermnesic doctor` / `status` now support
  `--check-dense-live` to opt into a real embedding smoke check while keeping default
  diagnostics offline-friendly and secret-free.

### Changed
- README and getting-started onboarding now lead with the local proof milestone before
  endpoint setup or remote-client connection.
- The remote-client smoke checklist now makes read-scope leak checks explicit for local absolute
  paths and private or `/mcp` endpoint URLs, records client-side write-refusal blocks as
  `INCONCLUSIVE/FAIL`, and uses a protected `scripts/<smoke-id>-protected-refusal.md` write so
  hosted clients can prove the MCP guard without tripping their own `AGENTS.md` safety layer first.
- The remote-client smoke checklist now records hosted ChatGPT and Claude as operator-approved
  read+write clients: true read-only grant refusal is N/A for those hosted clients, while
  read-scoped principal behavior remains covered by automated MCP/auth contract tests.
- `list_folders` and `hypermnesic list-folders --json` now include an `agent_instruction`
  field. It is `{source, content}` for direct root-local `AGENTS.md` guidance, falls back to
  direct `CLAUDE.md`, and is `null` when neither file exists at the requested root.
- `hypermnesic setup --resource` now defaults to `--public-url` for the common endpoint
  shape, while preserving explicit resource overrides for advanced deployments.
- OAuth consent now explains read/write scope consequences, generic-client warnings,
  reject/cancel choices, revocation guidance, and clearer write-scope refusal language.
- README, getting-started, plugin skills, glossary, and references now teach the memory taxonomy:
  Hypermnesic is durable project memory, while behavioural preferences and session state route to
  Honcho or an equivalent adjacent layer by default.
- Daily workflow docs now teach capture -> triage -> recall -> write -> review -> clean up,
  including recipes and the Obsidian companion's read-only role.
- README and launch docs now point to the public `hypermnesic-companion` repository and
  its first `0.3.0` release instead of the private-until-release staging language.
- README now opens with a local-proof demo asset, a 5-minute quickstart, and a scoped
  comparison against hosted memory layers.

### Fixed
- Public OAuth AS metadata now advertises public-client token and revocation auth support
  (`none`) alongside confidential-client methods, matching the DCR/token behavior and
  preventing Codex app connectors from staying stuck at 401 after OAuth authorization.
- Public OAuth clients can now refresh across `serve-cloud` restarts. The cloud lane persists
  DCR client registrations and live token state in an owner-only
  `.hypermnesic/cloud-oauth-state.json` file, while keeping `client-grants.json` as the
  secret-free owner-control metadata surface.
- The MCP server now advertises `hypermnesic_search` as a read-only compatibility alias for
  `search`, matching Codex app connector calls that prefix tool names.
- Incremental convergence now invalidates stale doc-surface vectors for changed markdown
  paths and lets the bounded dense fill refresh them without a full-vault reindex.
- Existing doc-lane rows are now reused reliably when writing refreshed doc-surface vectors.
- Dense embedding key lookup is now repo-scoped across CLI, setup/install, MCP serve, and
  diagnostics: process `OPENAI_API_KEY` still wins, but an explicit repo uses that repo's
  gitignored `.env` instead of depending on the caller's current working directory.
- Dense diagnostics now distinguish key configuration, opt-in live validation, missing/unbuilt
  indexes, and stale or absent vector coverage without printing secrets.
- MCP serving now refuses ambiguous custom `--index-db` paths without `--repo`, preventing
  dense credential lookup from guessing a vault from an unrelated parent directory.
- `commit_note` protected-path and write-scope refusals now survive Streamable HTTP structured-output
  validation, so remote clients receive a clean `{committed:false, refused:"..."}` payload instead
  of an MCP output validation error.
- Retrieval now skips orphaned disposable-index candidates instead of crashing when an FTS/vector
  row outlives its backing chunk row during projection churn.
- Degraded lexical recall now self-heals older FTS projections that omitted markdown headings,
  so committed notes remain recallable by title/body queries even when embeddings are unavailable.
- `think(topic, path=...)` now falls back to the active note's graph context when
  self-exclusion removes the only lexical hit, so well-linked notes still surface related
  material in degraded lexical-only clients such as the Obsidian companion.
- `list_folders` / `hypermnesic list-folders` now redact local absolute paths and endpoint URLs
  from returned `agent_instruction.content`, preventing read-only remote clients from receiving
  private host coordinates embedded in root-local guidance files.

## [0.0.6] — 2026-06-03

The think-surface quality release.

### Fixed
- **Thinking-mode (`think`) surface quality (U42–U47):** exclude the active note from
  its own results; resolve note titles by their H1 rather than the chunk section
  heading; strip a leading ATX marker from the topic; gate Socratic questions to
  note-grounded prompts; replace prose "tensions" with structured `unlinked` pairs
  (deduped by note).

### Changed
- Engine bumped `0.0.5 → 0.0.6` to force a clean redeploy.

## [0.0.5] — 2026-06-03

The serving-topology and write-surface release.

### Changed
- **Serving topology collapsed from four lanes to two:** a single **public OAuth
  `/mcp`** endpoint (Tailscale-funnel'd HTTPS; OAuth 2.1 with DCR + PKCE; read tools
  always, the gated `commit_note` write tool by scope) used by every remote client,
  plus a **tailnet read companion** (`:8848`, auth-off) for the Obsidian companion and
  the per-prompt recall hook.
- **Default write surface flipped from a 4-prefix allowlist to a blocklist**
  ("write-anywhere-under-guards"): a note may land anywhere in the vault except the
  protected classes; an explicit allowlist is now an opt-in way to *narrow* the
  surface. Gated on a signed blocklist write-surface security review.
- Engine bumped `0.0.4 → 0.0.5`; `__init__.__version__` synced to the authority.

### Added
- **`list_folders`** MCP read tool + **`list-folders`** CLI subcommand: discover the
  vault's folder taxonomy and writable locations (the `writable` flag matches exactly
  what `commit_note` accepts), via a single shared write-surface coercion.
- **`--allow-tailnet-write`**: a bounded opt-in that accepts tailnet membership as the
  write boundary (auth-off write-enabled serve), permitted **only** on a Tailscale
  CGNAT bind; all `commit_note` guards still apply.
- Governance-extension fence in `serialize.py` (refuses `Dockerfile`/`Makefile`/CI
  YAML/lockfiles/`.env*`/`package.json` everywhere) and case-folded protected-dir
  matching, so the blocklist default cannot land an executable/governance file.
- Per-tool MCP `outputSchema` declarations so connectors understand result shapes.

### Removed
- The `:8849` client-credentials Authorization Server lane and its `serve-auth` /
  `auth-add-client` subcommands — folded into the unified public OAuth endpoint.

### Fixed
- The convergence `manual_reindex_recommended` / degraded signal is surfaced in the
  read-tool responses (previously dropped).
- Test fixtures use a CGNAT documentation IP range instead of a real homelab IP.

## [0.0.4] — 2026-06-03

The one-command bring-up and distribution-generic plugin release.

### Added
- **`hypermnesic setup`**: one idempotent command brings the unified public OAuth
  endpoint online — render + start the service, persist the operator consent secret,
  configure the Tailscale funnel, and verify the live HTTPS discovery chain before
  reporting success.

### Changed
- The Claude Code / Codex plugin is now **distribution-generic** — it carries no
  operator hostname and no token; point it at your endpoint with `HYPERMNESIC_MCP_URL`.
- Slimmed to a single neutral `UserPromptSubmit` auto-recall hook.
- README reworked into a first-class quick start for the unified OAuth endpoint + CLI.

## [0.0.3 and earlier] — 2026-06-01 … 2026-06-02

Phase 0 → Phase 2.5 foundation (pre-public, internal milestones).

### Added
- **Hybrid retrieval core:** SQLite FTS5 (lexical) fused with sqlite-vec KNN (dense;
  OpenAI `text-embedding-3-large` @ 1536 dims) via RRF, degrading to lexical-only when
  embeddings are unavailable; entity-resolution and wikilink graph context.
- **Read-only MCP server** binding a specific Tailscale interface (refuses `0.0.0.0`).
- **Git-first `commit_note` write kernel:** diff-or-die frontmatter gate,
  protected-path write guard, append-only audit log, single-writer locks,
  worktree-isolated reindex — the index is always a rebuildable projection of the git
  tree (a reindex never loses a committed write).
- **Read-time convergence:** every read catches the index up to `HEAD` and closes a
  bounded dense slice, so a just-committed note is recall-able without a manual reindex.
- **Role-aware installer** (`single` | `master` | `client`) + an opt-in post-merge
  convergence hook.
- **Human/product surfaces:** thinking-mode, salience + spaced-review digest,
  serendipity connections, always-organized navigation, frictionless capture, and
  multi-format sidecar extraction (PDF/DOCX/XLSX/PPTX/PNG) via permissive extractors.
- **Obsidian companion** (`obsidian-plugin/`): a strictly read-only recall surface.
- **LongMemEval benchmark harness** (`harness/`) and a French/English retrieval-parity
  harness.

[Unreleased]: https://github.com/leonardsellem/hypermnesic/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/leonardsellem/hypermnesic/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/leonardsellem/hypermnesic/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/leonardsellem/hypermnesic/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/leonardsellem/hypermnesic/compare/v0.0.6...v0.1.0
[0.0.6]: https://github.com/leonardsellem/hypermnesic/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/leonardsellem/hypermnesic/releases/tag/v0.0.5
[0.0.4]: https://github.com/leonardsellem/hypermnesic/releases/tag/v0.0.4
