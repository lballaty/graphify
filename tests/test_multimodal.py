import json
import pytest

from graphify.multimodal import finalize_profile_run, prepare_profile_run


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

    result = finalize_profile_run(tmp_path, profile="docs", semantic_results_path=semantic_results, write_html=False)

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
    finalize_profile_run(tmp_path, profile="docs", semantic_results_path=semantic, write_html=False)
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
        finalize_profile_run(tmp_path, profile="docs", semantic_results_path=semantic, write_html=False)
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
    finalize_profile_run(
        tmp_path, profile="docs", semantic_results_path=semantic, write_html=False
    )

    outside_media = tmp_path / "media" / "outside.png"
    outside_media.parent.mkdir()
    outside_media.write_bytes(b"")
    prepared = prepare_profile_run(tmp_path, profile="docs")
    detection = json.loads(prepared["detection_path"].read_text())
    assert detection["files"]["document"] == [str(guide)]
    assert "Workload skip:" not in (detection.get("warning") or "")

    result = finalize_profile_run(
        tmp_path, profile="docs", semantic_results_path=semantic, write_html=False
    )
    assert result["profile_name"] == "docs"
    assert (tmp_path / "graphify-out" / "docs" / "graph.json").exists()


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

    result = finalize_profile_run(tmp_path, profile="docs", semantic_results_path=semantic_results, write_html=False)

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
    (batches / "batch-01.json").write_text(json.dumps([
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

    result = finalize_profile_run(tmp_path, profile="docs", semantic_results_path=batches, write_html=False)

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
    (results_dir / "chunk-001.json").write_text(json.dumps([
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
        assert "No semantic result JSON files found" in str(exc)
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

    try:
        finalize_profile_run(tmp_path, profile="docs", semantic_results_path=batches, write_html=False)
    except ValueError as exc:
        assert "Missing semantic chunk results" in str(exc)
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
    (batches / "batch-01.json").write_text(json.dumps([
        {
            "nodes": [],
            "edges": [],
            "hyperedges": [],
            "input_tokens": 1,
            "output_tokens": 1,
        }
    ]))

    result = finalize_profile_run(
        tmp_path,
        profile="docs",
        semantic_results_path=batches,
        write_html=False,
        allow_partial=True,
        max_failed_chunks=1,
    )

    assert result["expected_chunks"] == 2
    assert result["completed_chunks"] == 1
    assert result["failed_chunks"] == 1
