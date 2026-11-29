"""Profile-scoped multimodal Graphify run helpers."""
from __future__ import annotations

import json
from pathlib import Path


STATE_DIR_NAME = ".graphify-state"
SEMANTIC_PROMPTS_DIR_NAME = "semantic-prompts"
SEMANTIC_RESULTS_DIR_NAME = "semantic-results"


def _output_dir_for_profile(root: Path, profile: str | None) -> Path:
    return root / "graphify-out" if profile in (None, "default") else root / "graphify-out" / profile


def _state_dir_for_profile(root: Path, profile: str | None) -> Path:
    return _output_dir_for_profile(root, profile) / STATE_DIR_NAME


def _semantic_prompts_dir_for_profile(root: Path, profile: str | None) -> Path:
    return _state_dir_for_profile(root, profile) / SEMANTIC_PROMPTS_DIR_NAME


def _semantic_results_dir_for_profile(root: Path, profile: str | None) -> Path:
    return _state_dir_for_profile(root, profile) / SEMANTIC_RESULTS_DIR_NAME


def prepare_profile_run(
    root: str | Path,
    *,
    profile: str | None = None,
    follow_symlinks: bool = False,
    chunk_size: int = 22,
    deep_mode: bool = False,
    detection_snapshot: dict | None = None,
) -> dict:
    """Prepare multimodal profile-scoped extraction state and prompt artifacts."""
    from graphify.pipeline import (
        detect_for_profile,
        extract_structural_from_detection,
        prepare_semantic_extraction,
        render_semantic_chunk_prompt,
    )

    root_path = Path(root).resolve()
    prepared = detect_for_profile(
        root_path,
        profile=profile,
        follow_symlinks=follow_symlinks,
        stage_office_sidecars=True,
        detection_snapshot=detection_snapshot,
    )
    detection = prepared["detection"]
    ast = extract_structural_from_detection(detection)
    semantic = prepare_semantic_extraction(detection, root=root_path, chunk_size=chunk_size)

    total_chunks = len(semantic["chunks"])
    prompts = [
        {
            "chunk_num": idx,
            "total_chunks": total_chunks,
            "files": chunk,
            "prompt": render_semantic_chunk_prompt(
                chunk,
                chunk_num=idx,
                total_chunks=total_chunks,
                deep_mode=deep_mode,
            ),
        }
        for idx, chunk in enumerate(semantic["chunks"], start=1)
    ]

    output_dir = _output_dir_for_profile(root_path, prepared["profile_name"])
    state_dir = _state_dir_for_profile(root_path, prepared["profile_name"])
    prompts_dir = _semantic_prompts_dir_for_profile(root_path, prepared["profile_name"])
    results_dir = _semantic_results_dir_for_profile(root_path, prepared["profile_name"])
    state_dir.mkdir(parents=True, exist_ok=True)
    prompts_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    detection_path = state_dir / "detection.json"
    ast_path = state_dir / "ast.json"
    semantic_path = state_dir / "semantic-prep.json"
    prompts_path = state_dir / "semantic-prompts.json"
    metadata_path = state_dir / "run-metadata.json"
    from graphify.orchestration import build_manifest, save_manifest

    manifest = build_manifest(root_path, prepared["profile_name"], prompts, detection, cached_semantic=semantic["cached"])
    manifest_path = save_manifest(root_path, prepared["profile_name"], manifest)

    detection_path.write_text(json.dumps(detection, indent=2) + "\n", encoding="utf-8")
    ast_path.write_text(json.dumps(ast, indent=2) + "\n", encoding="utf-8")
    semantic_path.write_text(json.dumps(semantic, indent=2) + "\n", encoding="utf-8")
    prompts_path.write_text(json.dumps(prompts, indent=2) + "\n", encoding="utf-8")
    for prompt in prompts:
        chunk_num = int(prompt["chunk_num"])
        prompt_file = prompts_dir / f"chunk-{chunk_num:03d}.txt"
        metadata_file = prompts_dir / f"chunk-{chunk_num:03d}.json"
        prompt_file.write_text(prompt["prompt"] + "\n", encoding="utf-8")
        metadata_file.write_text(json.dumps(prompt, indent=2) + "\n", encoding="utf-8")
    metadata = {
        "root": str(root_path),
        "profile_name": prepared["profile_name"],
        "purpose": prepared["purpose"],
        "kind": prepared["kind"],
        "includes": prepared["includes"],
        "excludes": prepared["excludes"],
        "output_dir": str(output_dir),
        "state_dir": str(state_dir),
        "prompts_dir": str(prompts_dir),
        "results_dir": str(results_dir),
        "deep_mode": deep_mode,
        "chunk_size": chunk_size,
        "semantic_chunks": total_chunks,
        "manifest_id": manifest["manifest_id"],
    }
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    return {
        "metadata": metadata,
        "detection_path": detection_path,
        "ast_path": ast_path,
        "semantic_prep_path": semantic_path,
        "prompts_path": prompts_path,
        "prompts_dir": prompts_dir,
        "results_dir": results_dir,
        "needs_semantic_extraction": bool(semantic["chunks"]),
    }


def finalize_profile_run(
    root: str | Path,
    *,
    profile: str | None = None,
    semantic_results_path: str | Path | None = None,
    write_html: bool = True,
    write_graphml: bool = False,
    allow_partial: bool = False,
    max_failed_chunks: int | None = None,
) -> dict:
    """Finalize a prepared multimodal profile run from semantic JSON results."""
    from graphify.index import register_graph_output
    from graphify.pipeline import (
        build_graph_outputs,
        combine_semantic_chunk_results,
        finalize_profile_extraction,
        finalize_semantic_extraction,
        save_run_metadata,
    )

    root_path = Path(root).resolve()
    state_dir = _state_dir_for_profile(root_path, profile)
    metadata = json.loads((state_dir / "run-metadata.json").read_text(encoding="utf-8"))
    detection = json.loads((state_dir / "detection.json").read_text(encoding="utf-8"))
    ast = json.loads((state_dir / "ast.json").read_text(encoding="utf-8"))
    manifest_path = state_dir / "manifest-identity.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if metadata.get("manifest_id") != manifest.get("manifest_id"):
        raise ValueError("Prepared profile state is incomplete or inconsistent; rerun prepare-profile before finalizing.")

    if any(
        line.startswith("Workload skip:")
        for line in (detection.get("warning") or "").splitlines()
    ):
        raise ValueError(
            "Profile input refresh was incomplete because one or more inputs exceeded "
            "workload limits; previous graph outputs were preserved. Rerun after resolving "
            "the skipped inputs."
        )

    if semantic_results_path is None:
        semantic_input = Path(metadata.get("results_dir") or _semantic_results_dir_for_profile(root_path, profile))
    else:
        semantic_input = Path(semantic_results_path)
        if not semantic_input.is_absolute():
            semantic_input = Path.cwd() / semantic_input
    if semantic_input.is_dir():
        expected_results_dir = _semantic_results_dir_for_profile(root_path, metadata["profile_name"]).resolve()
        if semantic_input.resolve() != expected_results_dir:
            raise ValueError(
                "Finalization only accepts results atomically accepted into this profile's "
                f"semantic-results directory: {expected_results_dir}"
            )
        from graphify.orchestration import profile_status

        current = profile_status(root_path, metadata["profile_name"])
        expected_chunks = len(current["expected"])
        completed_ids = set(current["valid"])
        failed_chunks = expected_chunks - len(completed_ids)
        if current["rejected"]:
            raise ValueError("Profile has workload-rejected inputs; dispatch and finalization are blocked.")
        if current["duplicate"]:
            raise ValueError(f"Unexpected or duplicate semantic result files: {current['duplicate']}")
        if failed_chunks and not allow_partial:
            raise ValueError(
                "Semantic results are incomplete for the current manifest: "
                f"missing={current['missing']}, invalid={current['invalid']}, stale={current['stale']}. "
                f"Chunk identities: {current['issues']}. "
                "Use --allow-partial only for explicit recovery."
            )
        threshold = max_failed_chunks if max_failed_chunks is not None else expected_chunks // 2
        if failed_chunks > threshold:
            raise ValueError(
                f"Too many semantic chunks failed or are missing: {failed_chunks} of {expected_chunks}. "
                f"Threshold is {threshold}. Missing={current['missing']}, invalid={current['invalid']}, stale={current['stale']}"
            )
        results_dir = _semantic_results_dir_for_profile(root_path, metadata["profile_name"])
        chunk_results = []
        for ordinal in current["valid"]:
            chunk_file = results_dir / f"chunk-{int(ordinal):03d}.json"
            raw = json.loads(chunk_file.read_text(encoding="utf-8"))
            chunk_results.extend(raw if isinstance(raw, list) else [raw])
        semantic_new = combine_semantic_chunk_results(chunk_results)
    else:
        raise ValueError(
            "Semantic results must be accepted into this profile's semantic-results directory; "
            "use attempt staging and Graphify's accept-result API before finalizing."
        )
    completed_chunks = expected_chunks - failed_chunks

    semantic = finalize_semantic_extraction(
        json.loads((state_dir / "semantic-prep.json").read_text(encoding="utf-8"))["cached"],
        semantic_new,
        root=root_path,
    )
    output_dir = Path(metadata["output_dir"])
    if failed_chunks and allow_partial:
        # Partial artifacts are always isolated and never registered as the canonical graph.
        (state_dir / "semantic-partial.json").write_text(json.dumps(semantic, indent=2) + "\n", encoding="utf-8")
        recovery_dir = output_dir / "partial-recovery" / metadata["manifest_id"][:16]
        extraction = finalize_profile_extraction(ast, semantic)
        outputs = build_graph_outputs(
            extraction,
            detection,
            root=root_path,
            output_dir=recovery_dir,
            write_html=write_html,
            write_graphml=write_graphml,
        )
        save_run_metadata(detection, extraction, root=root_path, output_dir=recovery_dir)
        missing_chunks = [issue for issue in current["issues"]]
        recovery_record = {
            "partial": True,
            "manifest_id": metadata["manifest_id"],
            "expected_chunks": expected_chunks,
            "completed_chunks": completed_chunks,
            "missing_chunks": missing_chunks,
            "canonical_outputs_published": False,
        }
        (recovery_dir / "partial-recovery.json").write_text(json.dumps(recovery_record, indent=2) + "\n", encoding="utf-8")
        (recovery_dir / "RECOVERY.md").write_text(
            "# Partial Graphify Recovery\n\n"
            "This output is an explicit partial recovery artifact. It is not registered as the canonical graph.\n\n"
            f"Missing, invalid, or stale chunks: {', '.join(item['chunk'] for item in missing_chunks) or 'none'}\n",
            encoding="utf-8",
        )
        return {
            "output_dir": recovery_dir,
            "partial_recovery_dir": recovery_dir,
            "missing_chunks": missing_chunks,
            "profile_name": metadata["profile_name"],
            "graph_nodes": outputs["graph"].number_of_nodes(),
            "graph_edges": outputs["graph"].number_of_edges(),
            "communities": len(outputs["communities"]),
            "html_written": outputs["html_written"],
            "expected_chunks": expected_chunks,
            "completed_chunks": completed_chunks,
            "failed_chunks": failed_chunks,
            "partial_preserved": (output_dir / "graph.json").is_file(),
        }
    from graphify.detect import publish_office_sidecars

    sidecar_paths = publish_office_sidecars(detection)
    detection = dict(detection)
    detection["files"] = {
        kind: [sidecar_paths.get(path, path) for path in paths]
        for kind, paths in detection.get("files", {}).items()
    }
    for collection in ("nodes", "edges", "hyperedges"):
        for item in semantic.get(collection, []):
            source_file = item.get("source_file")
            if source_file in sidecar_paths:
                item["source_file"] = sidecar_paths[source_file]
    extraction = finalize_profile_extraction(ast, semantic)
    outputs = build_graph_outputs(
        extraction,
        detection,
        root=root_path,
        output_dir=output_dir,
        write_html=write_html,
        write_graphml=write_graphml,
    )
    save_run_metadata(detection, extraction, root=root_path, output_dir=output_dir)
    register_graph_output(
        metadata["profile_name"],
        output_dir,
        root=root_path,
        purpose=metadata["purpose"],
        kind=metadata.get("kind"),
        includes=metadata["includes"],
        excludes=metadata["excludes"],
        index_path=root_path / "graphify-out" / "index.json",
    )

    (state_dir / "semantic-final.json").write_text(json.dumps(semantic, indent=2) + "\n", encoding="utf-8")
    (state_dir / "extraction-final.json").write_text(json.dumps(extraction, indent=2) + "\n", encoding="utf-8")

    return {
        "output_dir": output_dir,
        "profile_name": metadata["profile_name"],
        "graph_nodes": outputs["graph"].number_of_nodes(),
        "graph_edges": outputs["graph"].number_of_edges(),
        "communities": len(outputs["communities"]),
        "html_written": outputs["html_written"],
        "expected_chunks": expected_chunks,
        "completed_chunks": completed_chunks,
        "failed_chunks": failed_chunks,
    }
