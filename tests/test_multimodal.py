import json
from pathlib import Path
import pytest

from graphify.multimodal import finalize_profile_run, prepare_profile_run


def _accept_result(root, payload, chunk_num=1):
    from graphify.orchestration import accept_result, reserve_attempt

    attempt = reserve_attempt(root, "docs", chunk_num, worker_id="test-worker")
    staging = __import__("pathlib").Path(attempt["staging_path"])
    staging.parent.mkdir(parents=True, exist_ok=True)
    staging.write_text(json.dumps(payload), encoding="utf-8")
    return accept_result(root, "docs", attempt["attempt_id"])


def test_prepare_profile_run_writes_state_and_prompts(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# Guide\n")

    result = prepare_profile_run(tmp_path, profile="docs", deep_mode=True)

    state_dir = tmp_path / "graphify-out" / "docs" / ".graphify-state"
    assert result["needs_semantic_extraction"] is True
    assert state_dir.exists()
    assert (state_dir / "semantic-prompts" / "chunk-001.txt").exists()
    assert (state_dir / "semantic-prompts" / "chunk-001.json").exists()
    assert (state_dir / "semantic-results").exists()
    prompts = json.loads((state_dir / "semantic-prompts.json").read_text())
    assert len(prompts) == 1
    assert "chunk 1 of 1" in prompts[0]["prompt"]
    assert "DEEP_MODE: be aggressive with INFERRED edges" in prompts[0]["prompt"]


def test_finalize_profile_run_writes_outputs_and_index(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "guide.md"
    doc.write_text("# Guide\nDecision log\n")

    prepare_profile_run(tmp_path, profile="docs")
    semantic_results = tmp_path / "semantic-results.json"
    semantic_results.write_text(json.dumps({
        "nodes": [
            {
                "id": "guide_concept",
                "label": "Guide Concept",
                "file_type": "document",
                "source_file": str(doc),
                "source_location": None,
            }
        ],
        "edges": [],
        "hyperedges": [],
        "input_tokens": 5,
        "output_tokens": 7,
    }))

    _accept_result(tmp_path, json.loads(semantic_results.read_text()))

    result = finalize_profile_run(tmp_path, profile="docs", write_html=False)

    assert result["profile_name"] == "docs"
    assert (tmp_path / "graphify-out" / "docs" / "graph.json").exists()
    assert (tmp_path / "graphify-out" / "docs" / "GRAPH_REPORT.md").exists()
    index = json.loads((tmp_path / "graphify-out" / "index.json").read_text())
    assert index["graphs"]["docs"]["purpose"] == "Docs profile"
    assert index["graphs"]["docs"]["graph_path"] == "graphify-out/docs/graph.json"
    assert (tmp_path / "graphify-out" / "docs" / "cost.json").exists()
    assert (tmp_path / "graphify-out" / "docs" / "manifest.json").exists()


def test_incomplete_profile_refresh_preserves_sidecar_graph_report_and_index(tmp_path, monkeypatch):
    from graphify.detect import convert_office_file
    from graphify.workload_limits import WorkloadLimitExceeded
    from docx import Document

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"docs": {"includes": ["**"], "excludes": [], "purpose": "Docs"}}
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    source = docs / "report.docx"
    document = Document()
    document.add_paragraph("cached content")
    document.save(source)
    good = docs / "later.md"
    good.write_text("later good input\n")

    prepare_profile_run(tmp_path, profile="docs")
    semantic = tmp_path / "semantic.json"
    semantic.write_text(json.dumps({"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}))
    _accept_result(tmp_path, json.loads(semantic.read_text()))
    finalize_profile_run(tmp_path, profile="docs", write_html=False)
    output_dir = tmp_path / "graphify-out" / "docs"
    preserved = {name: (output_dir / name).read_bytes() for name in ("graph.json", "GRAPH_REPORT.md")}
    index_before = (tmp_path / "graphify-out" / "index.json").read_bytes()
    sidecar = convert_office_file(source, tmp_path / "graphify-out" / "converted")
    assert sidecar is not None
    sidecar_before = sidecar.read_bytes()

    monkeypatch.setenv("GRAPHIFY_MAX_DOCX_CHARS", "1")
    refreshed = prepare_profile_run(tmp_path, profile="docs")
    refreshed_detection = json.loads(refreshed["detection_path"].read_text())
    assert str(good) in refreshed_detection["files"]["document"]
    assert "Workload skip:" in refreshed_detection["warning"]
    assert sidecar.read_bytes() == sidecar_before
    with pytest.raises(ValueError, match="refresh was incomplete"):
        finalize_profile_run(tmp_path, profile="docs", write_html=False)
    assert {name: (output_dir / name).read_bytes() for name in preserved} == preserved
    assert (tmp_path / "graphify-out" / "index.json").read_bytes() == index_before


def test_out_of_profile_workload_rejection_does_not_block_complete_refresh(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"docs": {"includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    guide = docs / "guide.md"
    guide.write_text("selected profile input\n")
    prepare_profile_run(tmp_path, profile="docs")
    semantic = tmp_path / "semantic.json"
    semantic.write_text(json.dumps({
        "nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0,
    }))
    _accept_result(tmp_path, json.loads(semantic.read_text()))
    finalize_profile_run(tmp_path, profile="docs", write_html=False)

    outside_media = tmp_path / "media" / "outside.png"
    outside_media.parent.mkdir()
    outside_media.write_bytes(b"")
    prepared = prepare_profile_run(tmp_path, profile="docs")
    detection = json.loads(prepared["detection_path"].read_text())
    assert detection["files"]["document"] == [str(guide)]
    assert "Workload skip:" not in (detection.get("warning") or "")

    result = finalize_profile_run(tmp_path, profile="docs", write_html=False)
    assert result["profile_name"] == "docs"
    assert (tmp_path / "graphify-out" / "docs" / "graph.json").exists()


def test_office_sidecar_stays_immutable_through_incomplete_refresh_and_retry_exhaustion(tmp_path):
    pytest.importorskip("docx")
    from docx import Document
    from graphify.orchestration import profile_status, reserve_attempt, worker_terminated

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"docs": {"includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    source = docs / "report.docx"
    document = Document()
    document.add_paragraph("old approved document")
    document.save(source)

    first_prepared = prepare_profile_run(tmp_path, profile="docs")
    first_detection = json.loads(first_prepared["detection_path"].read_text())
    first_sidecar = first_detection["office_sidecars"][0]
    staged_first = Path(first_sidecar["staged_path"])
    published_first = Path(first_sidecar["published_path"])
    assert staged_first.is_file()
    assert not published_first.exists()
    _accept_result(tmp_path, {"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0})
    finalize_profile_run(tmp_path, profile="docs", write_html=False)
    old_sidecar_bytes = published_first.read_bytes()
    old_graph_bytes = (tmp_path / "graphify-out/docs/graph.json").read_bytes()
    old_index_bytes = (tmp_path / "graphify-out/index.json").read_bytes()

    changed = Document()
    changed.add_paragraph("new edited document content")
    changed.save(source)
    second_prepared = prepare_profile_run(tmp_path, profile="docs")
    second_detection = json.loads(second_prepared["detection_path"].read_text())
    second_sidecar = second_detection["office_sidecars"][0]
    assert second_sidecar["staged_path"] != first_sidecar["staged_path"]
    assert Path(second_sidecar["staged_path"]).is_file()
    assert published_first.read_bytes() == old_sidecar_bytes
    assert profile_status(tmp_path, "docs")["pending"] == ["1"]
    assert profile_status(tmp_path, "docs")["stale"] == ["1"]

    timed_out = reserve_attempt(tmp_path, "docs", 1, worker_id="office-timeout", now=100, runtime_timeout=10)
    with pytest.raises(ValueError, match="prior attempt.*still live"):
        reserve_attempt(tmp_path, "docs", 1, worker_id="blocked-retry", now=111)
    worker_terminated(tmp_path, "docs", timed_out["attempt_id"], now=112)
    retry = reserve_attempt(tmp_path, "docs", 1, worker_id="office-retry", now=113)
    worker_terminated(tmp_path, "docs", retry["attempt_id"], now=114, failure_reason="retry exhausted")
    status = profile_status(tmp_path, "docs")
    assert status["exhausted"] == ["1"]
    assert status["pending"] == []
    assert published_first.read_bytes() == old_sidecar_bytes
    assert (tmp_path / "graphify-out/docs/graph.json").read_bytes() == old_graph_bytes
    assert (tmp_path / "graphify-out/index.json").read_bytes() == old_index_bytes
    assert not Path(second_sidecar["published_path"]).exists()


def test_finalize_profile_run_accepts_chunk_result_list(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "guide.md"
    doc.write_text("# Guide\nDecision log\n")

    prepare_profile_run(tmp_path, profile="docs")
    semantic_results = tmp_path / "semantic-results.json"
    semantic_results.write_text(json.dumps([
        {
            "nodes": [
                {
                    "id": "guide_concept",
                    "label": "Guide Concept",
                    "file_type": "document",
                    "source_file": str(doc),
                    "source_location": None,
                }
            ],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 5,
            "output_tokens": 7,
        }
    ]))

    _accept_result(tmp_path, json.loads(semantic_results.read_text()))

    result = finalize_profile_run(tmp_path, profile="docs", write_html=False)

    assert result["profile_name"] == "docs"
    assert (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "semantic-final.json").exists()
    assert (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "extraction-final.json").exists()


def test_finalize_profile_run_accepts_directory_of_batch_results(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "guide.md"
    doc.write_text("# Guide\nDecision log\n")

    prepare_profile_run(tmp_path, profile="docs")
    batches = tmp_path / "batches"
    batches.mkdir()
    payload = [
        {
            "nodes": [
                {
                    "id": "guide_concept",
                    "label": "Guide Concept",
                    "file_type": "document",
                    "source_file": str(doc),
                    "source_location": None,
                }
            ],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 5,
            "output_tokens": 7,
        }
    ]
    (batches / "batch-01.json").write_text(json.dumps(payload))
    _accept_result(tmp_path, payload)

    result = finalize_profile_run(tmp_path, profile="docs", write_html=False)

    assert result["profile_name"] == "docs"
    assert result["expected_chunks"] == 1
    assert result["completed_chunks"] == 1
    assert result["failed_chunks"] == 0


def test_finalize_profile_run_defaults_to_standard_semantic_results_dir(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "guide.md"
    doc.write_text("# Guide\nDecision log\n")

    prepare_profile_run(tmp_path, profile="docs")
    results_dir = tmp_path / "graphify-out" / "docs" / ".graphify-state" / "semantic-results"
    payload = [
        {
            "nodes": [
                {
                    "id": "guide_concept",
                    "label": "Guide Concept",
                    "file_type": "document",
                    "source_file": str(doc),
                    "source_location": None,
                }
            ],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 5,
            "output_tokens": 7,
        }
    ]
    _accept_result(tmp_path, payload)

    result = finalize_profile_run(tmp_path, profile="docs", write_html=False)

    assert result["profile_name"] == "docs"
    assert result["completed_chunks"] == 1


def test_finalize_profile_run_rejects_empty_default_results_dir(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# Guide\nDecision log\n")

    prepare_profile_run(tmp_path, profile="docs")

    try:
        finalize_profile_run(tmp_path, profile="docs", write_html=False)
    except ValueError as exc:
        assert "incomplete for the current manifest" in str(exc)
    else:
        raise AssertionError("Expected finalize_profile_run to reject an empty default semantic-results dir")


def test_finalize_profile_run_rejects_missing_chunks_without_allow_partial(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**", "notes/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    notes = tmp_path / "notes"
    docs.mkdir()
    notes.mkdir()
    (docs / "guide.md").write_text("# Guide\n")
    (notes / "note.md").write_text("# Note\n")

    prepare_profile_run(tmp_path, profile="docs", chunk_size=1)
    batches = tmp_path / "batches"
    batches.mkdir()
    (batches / "batch-01.json").write_text(json.dumps([
        {
            "nodes": [],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 1,
            "output_tokens": 1,
        }
    ]))

    _accept_result(tmp_path, json.loads((batches / "batch-01.json").read_text()))
    try:
        finalize_profile_run(tmp_path, profile="docs", write_html=False)
    except ValueError as exc:
        assert "missing=['2']" in str(exc)
    else:
        raise AssertionError("Expected finalize_profile_run to reject missing chunk results")


def test_finalize_profile_run_allows_partial_with_threshold(tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {
                "includes": ["docs/**", "notes/**"],
                "excludes": [],
                "purpose": "Docs profile",
            }
        }
    }))
    docs = tmp_path / "docs"
    notes = tmp_path / "notes"
    docs.mkdir()
    notes.mkdir()
    (docs / "guide.md").write_text("# Guide\n")
    (notes / "note.md").write_text("# Note\n")

    prepare_profile_run(tmp_path, profile="docs", chunk_size=1)
    batches = tmp_path / "batches"
    batches.mkdir()
    payload = [
        {
            "nodes": [],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 1,
            "output_tokens": 1,
        }
    ]
    (batches / "batch-01.json").write_text(json.dumps(payload))
    _accept_result(tmp_path, payload)

    result = finalize_profile_run(
        tmp_path,
        profile="docs",
        write_html=False,
        allow_partial=True,
        max_failed_chunks=1,
    )

    assert result["expected_chunks"] == 2
    assert result["completed_chunks"] == 1
    assert result["failed_chunks"] == 1
