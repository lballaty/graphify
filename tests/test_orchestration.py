import json

import pytest

from graphify.multimodal import finalize_profile_run, prepare_profile_run
from graphify.orchestration import (
    accept_result,
    profile_status,
    reserve_attempt,
    worker_terminated,
)


class FakeDispatcher:
    """Minimal fake runtime whose worker liveness survives coordinator objects."""

    def __init__(self, root):
        self.root = root

    def start(self, chunk, worker, *, now, timeout=None, cap=None):
        return reserve_attempt(
            self.root,
            "docs",
            chunk,
            worker_id=worker,
            now=now,
            runtime_timeout=timeout,
            runtime_cap=cap,
        )

    def terminate(self, attempt, *, now):
        worker_terminated(self.root, "docs", attempt["attempt_id"], now=now)


def _prepared(tmp_path, *, two_chunks=False):
    includes = ["docs/**", "notes/**"] if two_chunks else ["docs/**"]
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"includes": includes, "excludes": [], "purpose": "Docs"}}}))
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    if not (docs / "guide.md").exists():
        (docs / "guide.md").write_text("guide v1\n")
    if two_chunks:
        notes = tmp_path / "notes"
        notes.mkdir(exist_ok=True)
        (notes / "note.md").write_text("note v1\n")
    return prepare_profile_run(tmp_path, profile="docs", chunk_size=1)


def _stage(tmp_path, attempt, payload=None):
    path = __import__("pathlib").Path(attempt["staging_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload or {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1}))
    return path


def test_manifest_and_chunk_identity_change_when_source_changes_with_same_ordinal(tmp_path):
    _prepared(tmp_path)
    old = profile_status(tmp_path, "docs")
    old_chunk = json.loads((tmp_path / "graphify-out/docs/.graphify-state/semantic-prompts/chunk-001.json").read_text())
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="worker")
    _stage(tmp_path, attempt)
    source = tmp_path / "docs/guide.md"
    source.write_text("guide v2\n")
    prepare_profile_run(tmp_path, profile="docs", chunk_size=1)
    current = profile_status(tmp_path, "docs")
    assert current["manifest_id"] != old["manifest_id"]
    assert old_chunk["chunk_num"] == 1
    with pytest.raises(ValueError, match="Late or stale"):
        accept_result(tmp_path, "docs", attempt["attempt_id"])
    assert profile_status(tmp_path, "docs")["valid"] == []


def test_stale_accepted_chunk_is_pending_and_can_be_replaced_after_source_change(tmp_path):
    _prepared(tmp_path)
    first = reserve_attempt(tmp_path, "docs", 1, worker_id="worker-old")
    _stage(tmp_path, first)
    accept_result(tmp_path, "docs", first["attempt_id"])
    worker_terminated(tmp_path, "docs", first["attempt_id"])
    (tmp_path / "docs/guide.md").write_text("guide v2\n")
    prepare_profile_run(tmp_path, profile="docs", chunk_size=1)

    status = profile_status(tmp_path, "docs")
    assert status["stale"] == ["1"]
    assert status["pending"] == ["1"]
    second = reserve_attempt(tmp_path, "docs", 1, worker_id="worker-new")
    _stage(tmp_path, second)
    accept_result(tmp_path, "docs", second["attempt_id"])
    worker_terminated(tmp_path, "docs", second["attempt_id"])
    assert profile_status(tmp_path, "docs")["valid"] == ["1"]
    finalize_profile_run(tmp_path, profile="docs", write_html=False)
    assert (tmp_path / "graphify-out/docs/graph.json").is_file()


def test_status_is_read_only_and_reports_missing_and_valid_chunks(tmp_path):
    prepared = _prepared(tmp_path, two_chunks=True)
    state_files_before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="worker")
    _stage(tmp_path, attempt)
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    before = {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    status = profile_status(tmp_path, "docs")
    after = {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert status["expected"] == ["1", "2"]
    assert status["valid"] == ["1"]
    assert status["missing"] == ["2"]
    assert before == after
    assert prepared["metadata"]["manifest_id"] == status["manifest_id"]
    assert state_files_before


def test_cache_only_profile_auto_finalizes_without_semantic_dispatch(tmp_path):
    from graphify.__main__ import _run_high_level
    from graphify.cache import save_cached

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"kind": "docs", "includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}}))
    docs = tmp_path / "docs"
    docs.mkdir()
    guide = docs / "guide.md"
    guide.write_text("cached documentation\n")
    save_cached(guide, {"nodes": [], "edges": [], "hyperedges": []}, tmp_path)

    assert _run_high_level(tmp_path, run_type="docs", write_html=False) is True
    status = profile_status(tmp_path, "docs")
    assert status["expected"] == []
    assert status["complete"] is True
    assert (tmp_path / "graphify-out/docs/graph.json").is_file()


def test_50001_word_status_dispatch_and_grouped_refresh_do_not_assume_warning_text(tmp_path):
    from graphify.__main__ import _run_high_level

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"kind": "docs", "includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}}))
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "long.md").write_text("word " * 50_001)
    prepared = prepare_profile_run(tmp_path, profile="docs")
    assert prepared["metadata"]["semantic_chunks"] == 1
    manifest = json.loads((tmp_path / "graphify-out/docs/.graphify-state/manifest-identity.json").read_text())
    assert manifest["rejected"] == ""
    status = profile_status(tmp_path, "docs")
    assert status["rejected"] == []
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="large-corpus")
    assert attempt["chunk_num"] == 1
    worker_terminated(tmp_path, "docs", attempt["attempt_id"], failure_reason="test cleanup")
    assert _run_high_level(tmp_path, run_type="docs", write_html=False) is True
    assert profile_status(tmp_path, "docs")["expected"] == ["1"]


def test_one_chunk_payload_with_two_objects_cannot_hide_missing_chunk(tmp_path):
    _prepared(tmp_path, two_chunks=True)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="worker")
    fragment = {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}
    _stage(tmp_path, attempt, [fragment, fragment])
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    with pytest.raises(ValueError, match=r"missing=\['2'\]"):
        finalize_profile_run(tmp_path, profile="docs", write_html=False)


def test_unexpected_chunk_file_blocks_finalization_even_if_expected_chunks_are_valid(tmp_path):
    _prepared(tmp_path)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="worker")
    _stage(tmp_path, attempt)
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    extra = tmp_path / "graphify-out/docs/.graphify-state/semantic-results/chunk-999.json"
    extra.write_text("{}")
    assert profile_status(tmp_path, "docs")["duplicate"] == ["chunk-999.json"]
    with pytest.raises(ValueError, match="Unexpected or duplicate"):
        finalize_profile_run(tmp_path, profile="docs", write_html=False)


def test_unaccepted_result_file_is_stale_and_never_auto_finalized(tmp_path):
    prepared = _prepared(tmp_path)
    path = prepared["results_dir"] / "chunk-001.json"
    path.write_text(json.dumps({"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}))
    status = profile_status(tmp_path, "docs")
    assert status["stale"] == ["1"]
    with pytest.raises(ValueError, match="incomplete for the current manifest"):
        finalize_profile_run(tmp_path, profile="docs", write_html=False)


def test_incomplete_preparation_marker_stops_before_graph_writes(tmp_path):
    _prepared(tmp_path)
    manifest_path = tmp_path / "graphify-out/docs/.graphify-state/manifest-identity.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["manifest_id"] = "interrupted-write"
    manifest_path.write_text(json.dumps(manifest))
    status = profile_status(tmp_path, "docs")
    assert status["prepared_state_matches"] is False
    with pytest.raises(ValueError, match="state is incomplete or inconsistent"):
        finalize_profile_run(tmp_path, profile="docs", write_html=False)
    assert not (tmp_path / "graphify-out/docs/graph.json").exists()


def test_partial_recovery_keeps_prior_complete_graph_report_and_index(tmp_path):
    _prepared(tmp_path, two_chunks=True)
    for chunk in (1, 2):
        attempt = reserve_attempt(tmp_path, "docs", chunk, worker_id=f"worker-{chunk}")
        _stage(tmp_path, attempt)
        accept_result(tmp_path, "docs", attempt["attempt_id"])
        worker_terminated(tmp_path, "docs", attempt["attempt_id"])
    finalize_profile_run(tmp_path, profile="docs", write_html=False)
    preserved = {
        path: (tmp_path / path).read_bytes()
        for path in ("graphify-out/docs/graph.json", "graphify-out/docs/GRAPH_REPORT.md", "graphify-out/docs/manifest.json", "graphify-out/docs/cost.json", "graphify-out/index.json")
    }
    _prepared(tmp_path, two_chunks=True)
    (tmp_path / "docs/guide.md").write_text("guide changed\n")
    _prepared(tmp_path, two_chunks=True)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="partial")
    _stage(tmp_path, attempt)
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    result = finalize_profile_run(tmp_path, profile="docs", allow_partial=True, max_failed_chunks=1, write_html=False)
    assert result["partial_preserved"] is True
    assert result["partial_recovery_dir"].is_dir()
    assert {path: (tmp_path / path).read_bytes() for path in preserved} == preserved


def test_first_run_partial_recovery_never_publishes_canonical_graph_or_index(tmp_path):
    _prepared(tmp_path, two_chunks=True)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="partial-first-run")
    _stage(tmp_path, attempt)
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    worker_terminated(tmp_path, "docs", attempt["attempt_id"])

    result = finalize_profile_run(tmp_path, profile="docs", allow_partial=True, max_failed_chunks=1, write_html=False)

    assert result["missing_chunks"][0]["chunk"] == "2"
    assert (result["partial_recovery_dir"] / "partial-recovery.json").is_file()
    assert (result["partial_recovery_dir"] / "RECOVERY.md").is_file()
    assert not (tmp_path / "graphify-out/docs/graph.json").exists()
    assert not (tmp_path / "graphify-out/index.json").exists()


def test_cap_one_keeps_timed_out_live_worker_slot_across_restart_and_attempt_budget(tmp_path):
    _prepared(tmp_path, two_chunks=True)
    dispatcher = FakeDispatcher(tmp_path)
    first = dispatcher.start(1, "worker-a", now=100, timeout=10, cap=1)
    assert first["deadline"] == 110
    peak_live = profile_status(tmp_path, "docs")["live_workers"]
    late = _stage(tmp_path, first)
    with pytest.raises(ValueError, match="cap of 1"):
        dispatcher.start(2, "worker-b", now=111, cap=1)
    # A fresh coordinator reads the durable ledger. Timed-out work still owns the slot.
    with pytest.raises(ValueError, match="cap of 1"):
        dispatcher.start(1, "retry", now=112, cap=1)
    with pytest.raises(ValueError, match="Late or stale"):
        accept_result(tmp_path, "docs", first["attempt_id"], now=111)
    dispatcher.terminate(first, now=113)
    retry = dispatcher.start(1, "retry", now=114, cap=1)
    peak_live = max(peak_live, profile_status(tmp_path, "docs")["live_workers"])
    assert retry["attempt"] == 2
    dispatcher.terminate(retry, now=115)
    with pytest.raises(ValueError, match="exhausted"):
        dispatcher.start(1, "retry-3", now=116, cap=1)
    second = dispatcher.start(2, "worker-b", now=117, cap=1)
    peak_live = max(peak_live, profile_status(tmp_path, "docs")["live_workers"])
    assert second["chunk_num"] == 2
    assert peak_live == 1
    assert late.exists()


def test_acceptance_is_atomic_and_duplicate_does_not_replace_accepted_result(tmp_path):
    _prepared(tmp_path)
    first = reserve_attempt(tmp_path, "docs", 1, worker_id="worker-1")
    original = {"nodes": [{"id": "good"}], "edges": [], "hyperedges": [], "input_tokens": 1, "output_tokens": 1}
    _stage(tmp_path, first, original)
    accept_result(tmp_path, "docs", first["attempt_id"])
    accepted = tmp_path / "graphify-out/docs/.graphify-state/semantic-results/chunk-001.json"
    original_bytes = accepted.read_bytes()
    with pytest.raises(ValueError, match="Late or stale"):
        accept_result(tmp_path, "docs", first["attempt_id"])
    assert accepted.read_bytes() == original_bytes
    assert profile_status(tmp_path, "docs")["valid"] == ["1"]


def test_invalid_semantic_shape_is_rejected_then_valid_retry_is_accepted(tmp_path):
    _prepared(tmp_path)
    invalid = reserve_attempt(tmp_path, "docs", 1, worker_id="bad-worker")
    _stage(tmp_path, invalid, {"nodes": None, "edges": [], "hyperedges": []})
    with pytest.raises(ValueError, match="nodes must be a list"):
        accept_result(tmp_path, "docs", invalid["attempt_id"])
    worker_terminated(tmp_path, "docs", invalid["attempt_id"], failure_reason="invalid nodes field")
    assert profile_status(tmp_path, "docs")["valid"] == []
    valid = reserve_attempt(tmp_path, "docs", 1, worker_id="good-worker")
    _stage(tmp_path, valid)
    accept_result(tmp_path, "docs", valid["attempt_id"])
    worker_terminated(tmp_path, "docs", valid["attempt_id"])
    assert profile_status(tmp_path, "docs")["complete"] is True


def test_invalid_accepted_payload_is_recovery_required_not_completed(tmp_path):
    import hashlib
    from graphify.orchestration import profile_paths

    _prepared(tmp_path)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="valid-worker")
    _stage(tmp_path, attempt)
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    worker_terminated(tmp_path, "docs", attempt["attempt_id"])
    result_path = tmp_path / "graphify-out/docs/.graphify-state/semantic-results/chunk-001.json"
    invalid = json.dumps({"nodes": None, "edges": [], "hyperedges": []}).encode()
    result_path.write_bytes(invalid)
    accepted_path = profile_paths(tmp_path, "docs")[1]
    accepted = json.loads(accepted_path.read_text())
    accepted["results"]["1"]["payload_sha256"] = hashlib.sha256(invalid).hexdigest()
    accepted_path.write_text(json.dumps(accepted))

    status = profile_status(tmp_path, "docs")

    assert status["valid"] == []
    assert status["invalid"] == ["1"]
    assert status["recovery_required"] == ["1"]
    assert status["pending"] == []
    assert status["complete"] is False


def test_runtime_limits_and_unknown_live_worker_hold_dispatch_slot(tmp_path):
    _prepared(tmp_path, two_chunks=True)
    worker = reserve_attempt(tmp_path, "docs", 1, worker_id="slow-runtime", now=5, runtime_timeout=3, runtime_cap=1)
    assert worker["timeout_seconds"] == 3
    with pytest.raises(ValueError, match="cap of 1"):
        reserve_attempt(tmp_path, "docs", 2, worker_id="other", now=9, runtime_cap=1)
    worker_terminated(tmp_path, "docs", worker["attempt_id"], now=10)
    next_attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="retry", now=11, runtime_cap=1)
    assert next_attempt["attempt"] == 2


def test_status_reports_exhaustion_and_failure_reason_after_restart(tmp_path):
    _prepared(tmp_path)
    for number in (1, 2):
        attempt = reserve_attempt(tmp_path, "docs", 1, worker_id=f"worker-{number}")
        worker_terminated(tmp_path, "docs", attempt["attempt_id"], failure_reason=f"failure {number}")
    status = profile_status(tmp_path, "docs")
    assert status["exhausted"] == ["1"]
    assert status["pending"] == []
    assert status["failed"] == [
        {"chunk": "1", "chunk_id": status["chunk_identities"][0]["chunk_id"], "attempt": 1, "reason": "failure 1"},
        {"chunk": "1", "chunk_id": status["chunk_identities"][0]["chunk_id"], "attempt": 2, "reason": "failure 2"},
    ]


def test_workload_rejected_profile_cannot_dispatch(tmp_path, monkeypatch):
    from docx import Document

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}}))
    docs = tmp_path / "docs"
    docs.mkdir()
    document = Document()
    document.add_paragraph("oversized document text")
    document.save(docs / "large.docx")
    monkeypatch.setenv("GRAPHIFY_MAX_DOCX_CHARS", "1")
    prepare_profile_run(tmp_path, profile="docs")
    with pytest.raises(ValueError, match="workload-rejected"):
        reserve_attempt(tmp_path, "docs", 1, worker_id="blocked")
