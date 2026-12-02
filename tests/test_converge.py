"""U27 — the converge() primitive: host-aware catch-up + bounded dense fill.

Read-time convergence (KTD1/KTD2): one shared step that brings the index up to
HEAD and closes a bounded dense slice, lock-safe and never full-reindexing. The
lock-skip, oversized-delta, degraded, and authoring-host overlay paths are the
spec (test-first). Uses the offline FakeEmbedder + git-backed make_corpus.
"""

from __future__ import annotations

import subprocess

from hypermnesic import config, converge, serialize
from hypermnesic import embed as embed_mod
from hypermnesic import index as ix


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a],
                          capture_output=True, text=True).stdout.strip()


def _commit_file(repo, rel, body, msg="add"):
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(body, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", msg],
                   check=True, capture_output=True)


def _dense_finds(idx, fake_embedder, text, path):
    qvec = fake_embedder.embed([text])[0]
    return any(idx.get_chunk(c)["path"] == path for c, _ in idx.dense_search(qvec, k=10))


class _DownEmbedder:
    """Dim-correct but the API is unreachable — drives the degraded path."""
    dim = config.EMBED_DIM

    def embed(self, texts):
        raise embed_mod.EmbeddingError("API down")


class _CountingEmbedder:
    model = "fake-deterministic"
    dim = config.EMBED_DIM

    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts.extend(texts)
        return self.wrapped.embed(texts)


# --- debounce ---------------------------------------------------------------

def test_debounce_returns_early_without_relocking(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)            # HEAD == checkpoint
    first = converge.converge(repo, idx, fake_embedder)  # default debounce
    assert first.status == "converged"
    second = converge.converge(repo, idx, fake_embedder)  # immediately again
    assert second.status == "debounced"
    assert second.replayed == 0 and second.chunks_embedded == 0
    idx.close()


# --- happy path: catch_up + bounded embed, checkpoint advances --------------

def test_catch_up_replays_committed_files_then_embeds(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    for i in range(3):
        _commit_file(repo, f"n{i}.md", f"# N{i}\n\nFRESHMARKER body {i}.\n", f"add n{i}")
    head = _git(repo, "rev-parse", "HEAD")
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    assert res.status == "converged"
    assert res.replayed == 3 and res.checkpoint_advanced
    assert idx.get_checkpoint() == head                  # caught up to HEAD
    # lexical fresh immediately, and the bounded embed made them dense-findable
    assert any(idx.get_chunk(c)["path"] == "n0.md"
               for c, _ in idx.lexical_search("FRESHMARKER", k=10))
    assert res.chunks_embedded >= 3
    assert _dense_finds(idx, fake_embedder, "FRESHMARKER body 0.", "n0.md")
    assert not res.degraded
    idx.close()


def test_converge_refreshes_edited_file_doc_surface_without_full_reindex(
        make_corpus, fake_embedder, monkeypatch):
    repo = make_corpus({"a.md": "# A\n\nalpha original.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "a.md", "# A\n\nDOCSURFACE updated body.\n", "edit a")

    def _boom(*a, **k):
        raise AssertionError("converge must not call full reindex for edited doc surfaces")

    monkeypatch.setattr(ix, "reindex_isolated", _boom)
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0, embed_budget=10)

    assert res.status == "converged"
    assert res.replayed == 1
    assert res.docs_embedded == 1
    assert "a.md" not in idx.paths_missing_doc_vector()
    assert _dense_finds(idx, fake_embedder, "DOCSURFACE updated body.", "a.md")
    idx.close()


def test_converge_doc_surface_refresh_ignores_dirty_working_tree(
        make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha original.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "a.md", "# A\n\nCOMMITTED doc surface.\n", "edit a")
    (repo / "a.md").write_text("# A\n\nDIRTY doc surface.\n", encoding="utf-8")
    counting = _CountingEmbedder(fake_embedder)

    res = converge.converge(repo, idx, counting, debounce_seconds=0, embed_budget=10)

    assert res.status == "converged"
    assert res.replayed == 1 and res.docs_embedded == 1
    assert any("COMMITTED doc surface" in text for text in counting.texts)
    assert not any("DIRTY doc surface" in text for text in counting.texts)
    idx.close()


# --- KTD2: lock held by another holder → skip, serve current ----------------

def test_lock_held_skips_convergence_index_unchanged(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    cp_before = idx.get_checkpoint()
    _commit_file(repo, "b.md", "# B\n\nLOCKMARKER beta.\n", "add b")  # real work pending
    held = serialize.index_write_lock(repo).acquire()    # another holder owns the lock
    try:
        res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    finally:
        held.release()
    assert res.status == "lock_busy"
    assert idx.get_checkpoint() == cp_before             # checkpoint NOT advanced
    assert "b.md" not in idx.all_paths()                 # index left as-is
    idx.close()


# --- FR-R33: oversized delta → manual-reindex signal, no unbounded replay ---

def test_oversized_delta_signals_manual_reindex_no_replay(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    cp_before = idx.get_checkpoint()
    for i in range(4):
        _commit_file(repo, f"big{i}.md", f"# Big{i}\n\nbody {i}.\n", f"big {i}")
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0, max_delta_files=2)
    assert res.status == "oversized_delta"
    assert res.manual_reindex_recommended and res.replayed == 0
    assert idx.get_checkpoint() == cp_before             # no inline replay; left as-is
    assert "big0.md" not in idx.all_paths()
    idx.close()


# --- FR-R34: embedder failure → lexical catch-up completes, degraded --------

def test_embedder_failure_completes_lexical_and_advances_checkpoint(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "c.md", "# C\n\nDEGRADEDMARKER gamma.\n", "add c")
    head = _git(repo, "rev-parse", "HEAD")
    res = converge.converge(repo, idx, _DownEmbedder(), debounce_seconds=0)
    assert res.degraded is True
    assert res.degraded_reason == "embedding_error"
    assert res.replayed == 1 and res.checkpoint_advanced
    assert idx.get_checkpoint() == head                  # lexical/graph caught up
    # findable lexically despite the dead embedder
    assert any(idx.get_chunk(c)["path"] == "c.md"
               for c, _ in idx.lexical_search("DEGRADEDMARKER", k=10))
    # no zero-vectors written: c.md's chunks remain stale (absent from vec_chunks)
    c_cids = set(idx.chunks_for_path("c.md"))
    assert c_cids and c_cids.issubset(set(idx.stale_chunk_ids()))
    idx.close()


def test_converge_degraded_reason_surfaces_rate_limit(make_corpus, fake_embedder, monkeypatch):
    monkeypatch.setattr(ix, "_RATE_LIMIT_BACKOFF_SECONDS", (0, 0, 0))   # no real sleeps
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "c.md", "# C\n\nRATELIMITMARKER gamma.\n", "add c")

    class RateLimitedEmbedder:
        dim = config.EMBED_DIM

        def embed(self, texts):
            raise embed_mod.EmbeddingError("quota exhausted", reason="rate_limited")

    res = converge.converge(repo, idx, RateLimitedEmbedder(), debounce_seconds=0)

    assert res.degraded is True
    assert res.degraded_reason == "rate_limited"
    idx.close()


def test_embedder_failure_leaves_edited_doc_surface_missing_for_retry(
        make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha original.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "a.md", "# A\n\nDEGRADED edited body.\n", "edit a")

    res = converge.converge(repo, idx, _DownEmbedder(), debounce_seconds=0)

    assert res.degraded is True
    assert res.replayed == 1 and res.checkpoint_advanced
    assert any(idx.get_chunk(c)["path"] == "a.md"
               for c, _ in idx.lexical_search("DEGRADED", k=10))
    assert "a.md" in idx.paths_missing_doc_vector()
    idx.close()


def test_none_embedder_is_degraded_not_an_error(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "d.md", "# D\n\ndelta.\n", "add d")
    res = converge.converge(repo, idx, None, debounce_seconds=0)
    assert res.degraded is True and res.replayed == 1 and res.checkpoint_advanced
    idx.close()


# --- FR-R29/R35: authoring-host overlay vs replica projection ---------------

def test_authoring_host_overlay_indexes_uncommitted_without_advancing_checkpoint(
        make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    cp = idx.get_checkpoint()
    (repo / "draft.md").write_text("# Draft\n\nOVERLAYMARKER in progress.\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "draft.md"], check=True,
                   capture_output=True)                  # stage the draft for preview
    (repo / "loose.md").write_text("# Loose\n\nLOOSEMARKER untracked.\n", encoding="utf-8")
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0, authoring_host=True)
    assert res.status == "converged"
    assert "draft.md" in res.overlay_paths
    assert "loose.md" not in res.overlay_paths            # untracked is not admitted
    assert any(idx.get_chunk(c)["path"] == "draft.md"
               for c, _ in idx.lexical_search("OVERLAYMARKER", k=10))
    assert not any(idx.get_chunk(c)["path"] == "loose.md"
                   for c, _ in idx.lexical_search("LOOSEMARKER", k=10))
    assert res.chunks_embedded == 0 and res.docs_embedded == 0  # overlay is lexical-only
    assert idx.chunks_for_path("draft.md")
    assert set(idx.chunks_for_path("draft.md")).issubset(set(idx.stale_chunk_ids()))
    assert "draft.md" in idx.paths_missing_doc_vector()
    assert idx.get_checkpoint() == cp                    # overlay never advances checkpoint
    idx.close()


def test_replica_does_not_index_uncommitted_files(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    (repo / "draft.md").write_text("# Draft\n\nUNCOMMITTEDMARKER body.\n", encoding="utf-8")
    converge.converge(repo, idx, fake_embedder, debounce_seconds=0, authoring_host=False)
    assert "draft.md" not in idx.all_paths()             # replica projects committed SHAs only
    idx.close()


# --- FR-R32: convergence never triggers a full reindex ----------------------

def test_converge_never_calls_reindex_isolated(make_corpus, fake_embedder, monkeypatch):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "e.md", "# E\n\nepsilon.\n", "add e")

    def _boom(*a, **k):
        raise AssertionError("convergence must never call reindex_isolated (OOM scar, FR-R32)")

    monkeypatch.setattr(ix, "reindex_isolated", _boom)
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    assert res.status == "converged" and res.replayed == 1   # caught up without a full reindex
    idx.close()


# --- review fixes: pre-existing data-loss paths convergence now exercises -----

def test_converge_indexes_non_ascii_paths(make_corpus, fake_embedder):
    # git quotepath: a committed note with accented/CJK characters must be delta-replayed,
    # not silently dropped because git octal-escaped+quoted its path.
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "notes/café.md", "# Café\n\nACCENTMARKER éà content.\n", "add café")
    res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    assert res.replayed == 1
    assert "notes/café.md" in idx.all_paths()
    assert any(idx.get_chunk(c)["path"] == "notes/café.md"
               for c, _ in idx.lexical_search("ACCENTMARKER", k=10))
    idx.close()


def test_replay_preserves_path_when_git_show_fails(make_corpus, fake_embedder, monkeypatch):
    # A transient `git show` failure must NOT blank an indexed page (empty stdout →
    # upsert_lexical([]) would delete its chunks). The path keeps its existing rows.
    import types
    repo = make_corpus({"keep.md": "# Keep\n\nKEEPMARKER original.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "keep.md", "# Keep\n\nKEEPMARKER updated.\n", "update keep")
    orig = ix.subprocess.run

    def fake_run(cmd, *a, **k):
        if isinstance(cmd, (list, tuple)) and "show" in cmd:   # only the content fetch fails
            return types.SimpleNamespace(returncode=128, stdout="", stderr="simulated failure")
        return orig(cmd, *a, **k)

    monkeypatch.setattr(ix.subprocess, "run", fake_run)
    converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    assert "keep.md" in idx.all_paths()                       # not blanked by the failed show
    assert any(idx.get_chunk(c)["path"] == "keep.md"
               for c, _ in idx.lexical_search("KEEPMARKER", k=5))
    idx.close()


# --- U1: forced (debounce=0) convergence ignores a fresh stamp ----------------

def test_force_converge_ignores_fresh_debounce_stamp(make_corpus, fake_embedder):
    # The `retrieve --now` / `converge --now` path: debounce_seconds=0 forces a
    # non-debounced pass even with a fresh stamp, so a self-write committed inside
    # the window is caught — while the default (debounced) pass still skips it.
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    converge.converge(repo, idx, fake_embedder)                  # writes a fresh stamp
    _commit_file(repo, "self.md", "# Self\n\nSELFMARK body.\n", "add self")
    debounced = converge.converge(repo, idx, fake_embedder)      # default → debounced skip
    assert debounced.status == "debounced"
    assert "self.md" not in idx.all_paths()
    forced = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
    assert forced.status == "converged" and forced.replayed == 1
    assert "self.md" in idx.all_paths()                          # forced pass caught the self-write
    idx.close()


# --- LS-4058 U4: converge --batch + the adaptive outcome in --json -----------

def test_converge_reports_effective_batch_and_retries(make_corpus, fake_embedder,
                                                      monkeypatch, capsys):
    import json

    from hypermnesic import cli

    repo = make_corpus({f"n{i}.md": f"# N{i}\n\nmarker{i} body text.\n" for i in range(6)})
    idx = ix.build_index(repo, fake_embedder)
    ids = [r[0] for r in idx.conn.execute(
        "SELECT chunk_id FROM chunks ORDER BY chunk_id LIMIT 5")]
    idx.conn.executemany("DELETE FROM vec_chunks WHERE chunk_id=?", [(i,) for i in ids])
    idx.conn.commit()
    idx.close()

    class ThrottledEmbedder:
        model = fake_embedder.model
        dim = fake_embedder.dim

        def embed(self, texts):
            if len(texts) > 2:
                raise embed_mod.EmbeddingError("429 insufficient_quota", reason="rate_limited")
            return fake_embedder.embed(texts)

    monkeypatch.setattr(embed_mod, "OpenAIEmbedder", lambda **kw: ThrottledEmbedder())
    monkeypatch.setattr(ix, "_RATE_LIMIT_BACKOFF_SECONDS", (0, 0, 0))

    assert cli.main(["converge", str(repo), "--batch", "4", "--now", "--json"]) == 0

    out = json.loads(capsys.readouterr().out)
    assert out["chunks_embedded"] == 5
    assert out["effective_batch"] == 2             # --batch 4 rejected, 2 won
    assert out["rate_limit_retries"] == 1
    assert out["degraded_lexical_only"] is False   # the drain recovered, not degraded


# --- LS-4058 R3: early returns report the requested batch, not the default ----

def test_batch_preserved_on_returns_before_the_dense_fill(make_corpus, fake_embedder,
                                                        monkeypatch, capsys):
    """``effective_batch`` is the working batch in force at the end, so a pass that
    returns before the dense fill must still report the requested N — no 429 can have
    shrunk it. The debounced result is the one the post-merge hook/callers read most,
    so the dataclass default (128) there is a wrong value, not an uninformative one."""
    import json

    from hypermnesic import cli

    repo = make_corpus({f"n{i}.md": f"# N{i}\n\nmarker{i} body text.\n" for i in range(3)})
    ix.build_index(repo, fake_embedder)
    monkeypatch.setattr(embed_mod, "OpenAIEmbedder", lambda **kw: fake_embedder)

    # The non-debounced pass writes the stamp the default pass then trips over.
    assert cli.main(["converge", str(repo), "--batch", "4", "--now", "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "converged" and first["effective_batch"] == 4

    assert cli.main(["converge", str(repo), "--batch", "4", "--json"]) == 0
    debounced = json.loads(capsys.readouterr().out)
    assert debounced["status"] == "debounced"
    assert debounced["effective_batch"] == 4       # not the dataclass default 128
    assert debounced["rate_limit_retries"] == 0

    # The other pre-dense-fill early return reports N too (needs a non-empty delta).
    _commit_file(repo, "late.md", "# Late\n\nlate body.\n", "late")
    idx = ix.Index(ix.state_dir_for(repo) / "index.db")
    try:
        res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0,
                                max_delta_files=0, batch=8)
    finally:
        idx.close()
    assert res.status == "oversized_delta"
    assert res.effective_batch == 8
    assert res.rate_limit_retries == 0


# --- LS-4075 R3/R5: dense-maintenance deferral and the public 32 cap ---------

def test_dense_mutex_busy_preserves_lexical_progress_and_no_embed(make_corpus, fake_embedder):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    _commit_file(repo, "b.md", "# B\n\nBUSYMARKER beta.\n", "add b")
    counting = _CountingEmbedder(fake_embedder)

    held = serialize.dense_maintenance_lock(ix.state_dir_for(repo)).acquire()
    try:
        res = converge.converge(repo, idx, counting, debounce_seconds=0)
    finally:
        held.release()

    assert res.status == "converged"
    assert res.replayed == 1 and res.checkpoint_advanced
    assert res.chunks_embedded == 0 and res.docs_embedded == 0
    assert res.dense_deferred is True and res.dense_deferred_reason == "lock_busy"
    assert counting.texts == []                     # zero paid calls under contention
    assert any(idx.get_chunk(c)["path"] == "b.md"
               for c, _ in idx.lexical_search("BUSYMARKER", k=10))
    idx.close()


def test_scheduled_and_convergence_payloads_capped_at_32(make_corpus, fake_embedder):
    assert config.CONVERGE_EMBED_BUDGET == 32
    files = {f"doc{i:02d}.md": f"# Doc {i}\n\nmarker{i} body text.\n" for i in range(70)}
    repo = make_corpus(files)
    idx = ix.build_index(repo, fake_embedder)
    ids = [r[0] for r in idx.conn.execute(
        "SELECT chunk_id FROM chunks ORDER BY chunk_id LIMIT 65")]
    idx.conn.executemany("DELETE FROM vec_chunks WHERE chunk_id=?", [(i,) for i in ids])
    idx.conn.execute("DELETE FROM vec_docs")
    idx.conn.commit()

    sizes: list[int] = []

    class Recorder:
        model = fake_embedder.model
        dim = fake_embedder.dim

        def embed(self, texts):
            sizes.append(len(texts))
            return fake_embedder.embed(texts)

    scheduled = ix.embed_stale(idx, repo, Recorder(), batch=32, budget=32)
    assert scheduled["chunks_embedded"] == 32 and scheduled["docs_embedded"] == 32
    assert sizes and max(sizes) <= 32

    _commit_file(repo, "doc00.md", "# Doc 0\n\nCHANGED payload body.\n", "edit doc00")
    sizes.clear()
    res = converge.converge(repo, idx, Recorder(), debounce_seconds=0)
    assert res.status == "converged"
    assert sizes and max(sizes) <= 32               # pre-query fill stays at the 32 cap
    assert res.chunks_embedded <= 32 and res.docs_embedded <= 32
    idx.close()


# --- LS-4451: a hook run from a linked worktree must not move the checkpoint --

def test_converge_ignores_ambient_git_dir_from_linked_worktree(
        make_corpus, make_linked_worktree, fake_embedder, monkeypatch):
    repo = make_corpus({"a.md": "# A\n\nalpha.\n"})
    idx = ix.build_index(repo, fake_embedder)
    try:
        _wt, gitdir, head_a, head_b = make_linked_worktree(repo, {"b.md": "# B\n\nbeta.\n"})
        assert head_b != head_a                      # control: the lane really diverged
        monkeypatch.setenv("GIT_DIR", str(gitdir))
        res = converge.converge(repo, idx, fake_embedder, debounce_seconds=0)
        assert res.head == head_a
        assert res.checkpoint_advanced is False
        assert idx.get_checkpoint() == head_a
    finally:
        idx.close()
