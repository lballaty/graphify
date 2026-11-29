"""Tests for graphify CLI entry points."""
import json
import sys
from pathlib import Path

import pytest

from graphify.__main__ import main


def test_main_rebuild_code_uses_defaults(monkeypatch):
    captured = {}

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured["path"] = path
        captured["follow_symlinks"] = follow_symlinks
        captured["profile"] = profile
        captured["write_html"] = write_html
        captured["write_graphml"] = write_graphml
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "rebuild-code"])

    main()

    assert captured["path"] == Path(".")
    assert captured["follow_symlinks"] is False
    assert captured["profile"] is None
    assert captured["write_html"] is True
    assert captured["write_graphml"] is False


def test_main_rebuild_code_accepts_profile_and_graphml(monkeypatch):
    captured = {}

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured["path"] = path
        captured["follow_symlinks"] = follow_symlinks
        captured["profile"] = profile
        captured["write_html"] = write_html
        captured["write_graphml"] = write_graphml
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "rebuild-code", "repo", "--profile", "core", "--graphml", "--no-html", "--follow-symlinks"],
    )

    main()

    assert captured["path"] == Path("repo")
    assert captured["follow_symlinks"] is True
    assert captured["profile"] == "core"
    assert captured["write_html"] is False
    assert captured["write_graphml"] is True


def test_main_rebuild_code_exits_on_failure(monkeypatch):
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda *args, **kwargs: False)
    monkeypatch.setattr(sys, "argv", ["graphify", "rebuild-code", "repo"])

    with pytest.raises(SystemExit, match="1"):
        main()


def test_main_discover_profiles_prints_existing_state(tmp_path, monkeypatch, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"core": {"includes": ["src/**"], "excludes": []}}
    }))
    (tmp_path / "graphify-out").mkdir()
    (tmp_path / "graphify-out" / "index.json").write_text(json.dumps({
        "version": 1,
        "graphs": {"core": {"name": "core", "graph_path": "graphify-out/core/graph.json"}},
    }))
    monkeypatch.setattr(sys, "argv", ["graphify", "discover-profiles", str(tmp_path)])

    main()

    captured = capsys.readouterr()
    # Human guidance goes to stderr; stdout must stay clean JSON for machine
    # downstream consumers parse discover-profiles stdout as a single object.
    assert "Found existing saved profiles" in captured.err
    assert "Found existing indexed outputs" in captured.err
    assert "Use --rediscover to view fresh heuristic candidates" in captured.err
    json.loads(captured.out)  # stdout is exactly one valid JSON object


def test_main_discover_profiles_uses_saved_profiles_as_primary_output(tmp_path, monkeypatch, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "runtime": {"includes": ["src/**"], "excludes": ["training/**"], "purpose": "Saved runtime"}
        }
    }))
    (tmp_path / "src").mkdir()
    (tmp_path / "training").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    (tmp_path / "training" / "task.py").write_text("x = 1\n")
    monkeypatch.setattr(sys, "argv", ["graphify", "discover-profiles", str(tmp_path)])

    main()

    out = capsys.readouterr().out
    assert '"proposal_source": "saved"' in out
    assert '"runtime"' in out
    assert '"Saved runtime"' in out
    assert '"core"' not in out


def test_main_discover_profiles_avoids_reserved_default_with_unicode_parent(tmp_path, monkeypatch, capsys):
    for area in ("default", "backend", "ui"):
        area_dir = tmp_path / "工具" / area
        area_dir.mkdir(parents=True)
        (area_dir / "example.py").write_text("value = 1\n")
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "discover-profiles", str(tmp_path), "--write"],
    )

    main()

    captured = capsys.readouterr()
    proposal = json.loads(captured.out)
    profiles = proposal["profiles"]
    assert set(profiles) == {"core", "backend", "default-2", "ui"}
    assert "default" not in profiles
    assert profiles["default-2"]["includes"] == ["工具/default/**"]
    assert profiles["core"]["includes"] == ["工具/**"]
    saved = json.loads((tmp_path / ".graphifyprofiles.json").read_text())
    assert saved["profiles"] == profiles


def test_main_discover_profiles_applies_profile_renames(tmp_path, monkeypatch, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "training").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    (tmp_path / "training" / "task.py").write_text("x = 1\n")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "graphify",
            "discover-profiles",
            str(tmp_path),
            "--rename",
            "core=runtime",
            "--rename",
            "training=model-training",
        ],
    )

    main()

    out = capsys.readouterr().out
    assert '"runtime"' in out
    assert '"model-training"' in out


def test_main_discover_profiles_rediscover_can_rename_without_changing_existing_state(tmp_path, monkeypatch, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    config = tmp_path / ".graphifyprofiles.json"
    original_config = b'{"profiles":{"reviewed":{"kind":"code","includes":["src/**"],"excludes":[]}}}\n'
    config.write_bytes(original_config)
    (tmp_path / "graphify-out").mkdir()
    index = tmp_path / "graphify-out" / "index.json"
    original_index = b'{"version":1,"graphs":{"reviewed":{"name":"reviewed"}}}\n'
    index.write_bytes(original_index)
    monkeypatch.setattr(sys, "argv", ["graphify", "discover-profiles", str(tmp_path), "--rediscover", "--rename", "core=runtime"])

    main()

    output = json.loads(capsys.readouterr().out)
    assert output["proposal_source"] == "heuristic"
    assert "runtime" in output["profiles"]
    assert config.read_bytes() == original_config
    assert index.read_bytes() == original_index


def test_main_discover_profiles_validates_reviewed_file_before_any_write(tmp_path, monkeypatch, capsys):
    proposal_file = tmp_path / "reviewed.json"
    proposal_file.write_text(json.dumps({"profiels": {"new": {"includes": ["src/**"]}}}))
    config = tmp_path / ".graphifyprofiles.json"
    original = b'{"profiles":{"stable":{"kind":"code","includes":["src/**"],"excludes":[]}}}\n'
    config.write_bytes(original)
    (tmp_path / "graphify-out").mkdir()
    index = tmp_path / "graphify-out" / "index.json"
    index_bytes = b'{"version":1,"graphs":{"stable":{"name":"stable"}}}\n'
    index.write_bytes(index_bytes)
    monkeypatch.setattr(sys, "argv", ["graphify", "discover-profiles", str(tmp_path), "--proposal-file", str(proposal_file), "--write"])

    with pytest.raises(SystemExit, match="1"):
        main()

    assert "Invalid reviewed profile proposal" in capsys.readouterr().err
    assert config.read_bytes() == original
    assert index.read_bytes() == index_bytes


def test_main_discover_profiles_reviewed_file_writes_config_only(tmp_path, monkeypatch, capsys):
    proposal_file = tmp_path / "reviewed.json"
    proposal_file.write_text(json.dumps({"profiles": {"runtime": {"kind": "code", "includes": ["src/**"], "excludes": []}}}))
    (tmp_path / "graphify-out").mkdir()
    index = tmp_path / "graphify-out" / "index.json"
    index_bytes = b'{"version":1,"graphs":{"old":{"name":"old"}}}\n'
    index.write_bytes(index_bytes)
    monkeypatch.setattr(sys, "argv", ["graphify", "discover-profiles", str(tmp_path), "--proposal-file", str(proposal_file), "--write"])

    main()

    assert json.loads((tmp_path / ".graphifyprofiles.json").read_text())["profiles"].keys() == {"runtime"}
    assert index.read_bytes() == index_bytes
    assert "Saved profile proposal" in capsys.readouterr().err


def test_main_discover_profiles_rejects_rename_when_saved_profiles_exist(tmp_path, monkeypatch):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"core": {"includes": ["src/**"], "excludes": []}}
    }))
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "discover-profiles", str(tmp_path), "--rename", "core=runtime"],
    )

    with pytest.raises(SystemExit, match="1"):
        main()


def test_main_build_profiles_fresh_root_previews_without_writing_or_building(monkeypatch, tmp_path, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    rebuilt = []
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda *args, **kwargs: rebuilt.append(kwargs) or True)
    monkeypatch.setattr(sys, "argv", ["graphify", "build-profiles", str(tmp_path), "--rename", "core=runtime"])

    with pytest.raises(SystemExit, match="2"):
        main()

    captured = capsys.readouterr()
    assert "runtime" in json.loads(captured.out)["profiles"]
    assert "--accept-proposal" in captured.err
    assert "--rename core=runtime" in captured.err
    assert not (tmp_path / ".graphifyprofiles.json").exists()
    assert not (tmp_path / "graphify-out").exists()
    assert rebuilt == []


def test_main_build_profiles_reuses_existing_saved_profiles(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "core": {"includes": ["src/**"], "excludes": []},
            "training": {"includes": ["training/**"], "excludes": []},
        }
    }))
    (tmp_path / "graphify-out").mkdir()
    (tmp_path / "graphify-out" / "index.json").write_text(json.dumps({
        "version": 1,
        "graphs": {"core": {"name": "core", "graph_path": "graphify-out/core/graph.json"}},
    }))
    captured = []

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.append((path, profile, write_html, write_graphml))
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "build-profiles", str(tmp_path), "--graphml", "--no-html"])

    main()

    assert captured == [
        (Path(str(tmp_path)), "core", False, True),
        (Path(str(tmp_path)), "training", False, True),
    ]
    out = capsys.readouterr().out
    assert "Reusing existing saved profiles" in out


def test_main_build_profiles_skips_docs_profiles_with_next_command(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []},
            "runtime": {"kind": "code", "includes": ["src/**"], "excludes": []},
        }
    }))
    built = []
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda path, **kwargs: built.append(kwargs["profile"]) or True)
    monkeypatch.setattr(sys, "argv", ["graphify", "build-profiles", str(tmp_path)])

    main()

    assert built == ["runtime"]
    assert "Skipping non-code profiles: docs" in capsys.readouterr().err


def test_main_build_profiles_docs_only_config_is_successful_noop(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []}}
    }))
    rebuilt = []
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda *args, **kwargs: rebuilt.append(kwargs) or True)
    monkeypatch.setattr(sys, "argv", ["graphify", "build-profiles", str(tmp_path)])

    main()

    assert rebuilt == []
    assert "No code profiles to build" in capsys.readouterr().out


def test_main_build_profiles_saves_and_rebuilds_new_proposal(monkeypatch, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "training").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    (tmp_path / "training" / "task.py").write_text("x = 1\n")
    captured = []

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.append(profile)
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "build-profiles", str(tmp_path), "--accept-proposal"])

    main()

    saved = json.loads((tmp_path / ".graphifyprofiles.json").read_text())
    assert set(saved["profiles"]) == {"core", "full-first-party", "training"}
    assert captured == ["core", "training", "full-first-party"]


def test_main_accept_proposal_builds_profiles_for_special_nested_directory_names(monkeypatch, tmp_path):
    areas = ("backend", "ui kit", "ui-kit", "@scope")
    for area in areas:
        area_dir = tmp_path / "packages" / "platform" / area
        area_dir.mkdir(parents=True)
        (area_dir / "main.py").write_text("def main():\n    return 1\n")

    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "build-profiles", str(tmp_path), "--accept-proposal", "--no-html"],
    )

    main()

    config = json.loads((tmp_path / ".graphifyprofiles.json").read_text())
    profiles = config["profiles"]
    nested_names = {
        "packages-platform-backend",
        "packages-platform-ui-kit",
        "packages-platform-ui-kit-2",
        "packages-platform-scope",
    }
    assert set(profiles) == {"core", *nested_names}
    assert profiles["packages-platform-ui-kit"]["includes"] == ["packages/platform/ui kit/**"]
    assert profiles["packages-platform-ui-kit-2"]["includes"] == ["packages/platform/ui-kit/**"]
    assert profiles["packages-platform-scope"]["includes"] == ["packages/platform/@scope/**"]

    index = json.loads((tmp_path / "graphify-out" / "index.json").read_text())
    assert set(index["graphs"]) == {"core", *nested_names}
    for profile_name in {"core", *nested_names}:
        profile_output = tmp_path / "graphify-out" / profile_name
        assert (profile_output / "graph.json").is_file()
        assert (profile_output / "GRAPH_REPORT.md").is_file()


def test_main_build_profiles_applies_profile_renames_before_saving(monkeypatch, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "training").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    (tmp_path / "training" / "task.py").write_text("x = 1\n")
    captured = []

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.append(profile)
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "graphify",
            "build-profiles",
            str(tmp_path),
            "--accept-proposal",
            "--rename",
            "core=runtime",
            "--rename",
            "training=model-training",
        ],
    )

    main()

    saved = json.loads((tmp_path / ".graphifyprofiles.json").read_text())
    assert set(saved["profiles"]) == {"runtime", "model-training", "full-first-party"}
    assert captured == ["runtime", "model-training", "full-first-party"]


def test_main_build_profiles_rejects_rename_when_reusing_existing_profiles(monkeypatch, tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"core": {"includes": ["src/**"], "excludes": []}}
    }))
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "build-profiles", str(tmp_path), "--rename", "core=runtime"],
    )

    with pytest.raises(SystemExit, match="1"):
        main()


def test_main_run_code_uses_saved_code_profiles(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "platform-backend": {"kind": "code", "includes": ["src/**"], "excludes": []},
            "platform-docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []},
        }
    }))
    captured = []

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.append((path, profile, write_html, write_graphml, follow_symlinks))
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "code", str(tmp_path), "--graphml", "--no-html"])

    main()

    assert captured == [(Path(str(tmp_path)), "platform-backend", False, True, False)]
    assert "Running code profiles: platform-backend" in capsys.readouterr().out


def test_main_run_code_falls_back_to_default_rebuild_without_saved_profiles(monkeypatch, tmp_path, capsys):
    captured = {}

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.update(
            path=path,
            profile=profile,
            write_html=write_html,
            write_graphml=write_graphml,
            follow_symlinks=follow_symlinks,
        )
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "code", str(tmp_path)])

    main()

    assert captured["path"] == Path(str(tmp_path))
    assert captured["profile"] is None
    assert "Falling back to the default single-graph code rebuild" in capsys.readouterr().out


def test_main_run_docs_prepares_multimodal_profiles(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "platform-docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []},
            "planning-and-status": {"kind": "planning", "includes": ["plans/**"], "excludes": []},
            "platform-backend": {"kind": "code", "includes": ["src/**"], "excludes": []},
        }
    }))
    prepared = []

    def fake_prepare(
        path, *, profile=None, follow_symlinks=False, chunk_size=22, deep_mode=False,
        detection_snapshot=None,
    ):
        prepared.append((path, profile, chunk_size, deep_mode, detection_snapshot))
        return {
            "metadata": {"profile_name": profile},
            "detection_path": tmp_path / "detection.json",
            "ast_path": tmp_path / "ast.json",
            "semantic_prep_path": tmp_path / "semantic-prep.json",
            "prompts_path": tmp_path / f"{profile}-prompts.json",
            "needs_semantic_extraction": True,
        }

    monkeypatch.setattr("graphify.multimodal.prepare_profile_run", fake_prepare)
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "docs", str(tmp_path), "--chunk-size", "10", "--deep-mode"])

    main()

    assert [item[:4] for item in prepared] == [
        (Path(str(tmp_path)), "planning-and-status", 10, True),
        (Path(str(tmp_path)), "platform-docs", 10, True),
    ]
    assert prepared[0][4] is not None
    assert prepared[0][4] is prepared[1][4]
    out = capsys.readouterr().out
    assert "Preparing multimodal profiles: planning-and-status, platform-docs" in out
    assert "semantic extraction still required" in out


def test_main_run_all_processes_docs_only_config_without_code_fallback(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []}}
    }))
    rebuilt = []
    prepared = []
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda *args, **kwargs: rebuilt.append(kwargs) or True)
    monkeypatch.setattr("graphify.multimodal.prepare_profile_run", lambda path, **kwargs: prepared.append(kwargs) or {"prompts_path": "prompts.json"})
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "all", str(tmp_path)])

    main()

    assert rebuilt == []
    assert [item["profile"] for item in prepared] == ["docs"]
    assert "semantic extraction still required" in capsys.readouterr().out


def test_main_run_all_still_processes_docs_when_code_group_fails(monkeypatch, tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "runtime": {"kind": "code", "includes": ["src/**"], "excludes": []},
            "docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []},
        }
    }))
    prepared = []
    monkeypatch.setattr("graphify.watch._rebuild_code", lambda *args, **kwargs: False)
    monkeypatch.setattr("graphify.multimodal.prepare_profile_run", lambda path, **kwargs: prepared.append(kwargs["profile"]) or {"prompts_path": "prompts.json"})
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "all", str(tmp_path)])

    with pytest.raises(SystemExit, match="1"):
        main()

    assert prepared == ["docs"]


def test_main_run_docs_with_no_matching_profiles_is_successful_noop(tmp_path, monkeypatch, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {"runtime": {"kind": "code", "includes": ["src/**"], "excludes": []}}
    }))
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "docs", str(tmp_path)])

    main()

    assert "nothing to do" in capsys.readouterr().out


def test_main_run_docs_auto_finalizes_from_default_results_dir(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "platform-docs": {"kind": "docs", "includes": ["docs/**"], "excludes": []},
        }
    }))
    prepared = []
    finalized = []

    def fake_prepare(
        path, *, profile=None, follow_symlinks=False, chunk_size=22, deep_mode=False,
        detection_snapshot=None,
    ):
        prepared.append(profile)
        results_dir = tmp_path / "graphify-out" / profile / ".graphify-state" / "semantic-results"
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "chunk-001.json").write_text("[]")
        return {
            "metadata": {"profile_name": profile},
            "detection_path": tmp_path / "detection.json",
            "ast_path": tmp_path / "ast.json",
            "semantic_prep_path": tmp_path / "semantic-prep.json",
            "prompts_path": tmp_path / f"{profile}-prompts.json",
            "prompts_dir": tmp_path / "prompts",
            "results_dir": results_dir,
            "needs_semantic_extraction": True,
        }

    def fake_finalize(
        path,
        *,
        profile=None,
        semantic_results_path=None,
        write_html=True,
        write_graphml=False,
        allow_partial=False,
        max_failed_chunks=None,
    ):
        finalized.append((profile, Path(semantic_results_path)))
        return {
            "profile_name": profile,
            "graph_nodes": 1,
            "graph_edges": 0,
            "communities": 1,
        }

    monkeypatch.setattr("graphify.multimodal.prepare_profile_run", fake_prepare)
    monkeypatch.setattr("graphify.multimodal.finalize_profile_run", fake_finalize)
    monkeypatch.setattr(sys, "argv", ["graphify", "run", "docs", str(tmp_path)])

    main()

    assert prepared == ["platform-docs"]
    assert finalized == [("platform-docs", tmp_path / "graphify-out" / "platform-docs" / ".graphify-state" / "semantic-results")]
    assert "Finalized profile platform-docs" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["run", "update"])
def test_grouped_docs_snapshot_preserves_outputs_and_unrelated_index(
    command, monkeypatch, tmp_path, capsys
):
    from graphify.multimodal import finalize_profile_run, prepare_profile_run

    profiles = {
        "docs": {"kind": "docs", "includes": ["docs/**"], "excludes": [], "purpose": "Docs"},
        "planning": {"kind": "planning", "includes": ["plans/**"], "excludes": [], "purpose": "Planning"},
    }
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": profiles}))
    for relative, contents in {
        "docs/guide.md": "# Guide\nDocumentation source.\n",
        "docs/architecture.md": "# Architecture\nGraph output source.\n",
        "plans/roadmap.md": "# Roadmap\nPlanning source.\n",
        "plans/decision.md": "# Decision\nDesign source.\n",
    }.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    out = tmp_path / "graphify-out"
    out.mkdir()
    (out / "index.json").write_text(json.dumps({
        "version": 1,
        "graphs": {"unrelated": {"name": "unrelated", "graph_path": "graphify-out/unrelated/graph.json"}},
    }))
    result_payload = {
        "nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0,
    }
    for name in profiles:
        prepared = prepare_profile_run(tmp_path, profile=name)
        from graphify.orchestration import accept_result, reserve_attempt

        attempt = reserve_attempt(tmp_path, name, 1, worker_id="snapshot-test")
        staged = Path(attempt["staging_path"])
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text(json.dumps(result_payload))
        accept_result(tmp_path, name, attempt["attempt_id"])
        finalize_profile_run(
            tmp_path,
            profile=name,
            write_html=False,
        )

    def generated_state():
        collected = {}
        for name in profiles:
            state = out / name / ".graphify-state"
            collected[name] = {
                "detection": json.loads((state / "detection.json").read_text()),
                "prompts": (state / "semantic-prompts.json").read_bytes(),
                "prompt_file": (state / "semantic-prompts" / "chunk-001.txt").read_bytes(),
                "graph": json.loads((out / name / "graph.json").read_text()),
                "report": (out / name / "GRAPH_REPORT.md").read_bytes(),
            }
        collected["index"] = json.loads((out / "index.json").read_text())
        return collected

    independent_outputs = generated_state()
    assert "unrelated" in independent_outputs["index"]["graphs"]

    import graphify.detect

    original_detect = graphify.detect.detect
    calls = []

    def counted_detect(*args, **kwargs):
        calls.append(args[0])
        return original_detect(*args, **kwargs)

    monkeypatch.setattr("graphify.detect.detect", counted_detect)
    monkeypatch.setattr(sys, "argv", ["graphify", command, "docs", str(tmp_path), "--no-html"])
    main()

    assert len(calls) == 1
    assert generated_state() == independent_outputs
    assert "unrelated" in json.loads((out / "index.json").read_text())["graphs"]
    capsys.readouterr()


def test_grouped_docs_update_uses_fresh_detection_after_source_changes(monkeypatch, tmp_path, capsys):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "docs": {"kind": "mixed", "includes": ["docs/**"], "excludes": [], "purpose": "Docs and code"},
            "planning": {"kind": "planning", "includes": ["plans/**"], "excludes": [], "purpose": "Planning"},
        }
    }))
    docs = tmp_path / "docs"
    plans = tmp_path / "plans"
    docs.mkdir()
    plans.mkdir()
    changed_code = docs / "source.py"
    changed_code.write_text("def before_change():\n    return 1\n")
    removed = docs / "removed.md"
    removed.write_text("# Removed\n")
    (plans / "plan.md").write_text("# Plan\n")

    import graphify.detect

    original_detect = graphify.detect.detect
    calls = []

    def counted_detect(*args, **kwargs):
        calls.append(args[0])
        return original_detect(*args, **kwargs)

    monkeypatch.setattr("graphify.detect.detect", counted_detect)
    monkeypatch.setattr(sys, "argv", ["graphify", "update", "docs", str(tmp_path), "--no-html"])
    main()
    first_detection = json.loads(
        (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "detection.json").read_text()
    )
    first_ast = json.loads(
        (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "ast.json").read_text()
    )
    assert len(calls) == 1
    assert str(removed) in first_detection["files"]["document"]
    assert any(node["label"] == "before_change()" for node in first_ast["nodes"])

    changed_code.write_text("def after_change():\n    return 2\n")
    removed.unlink()
    added = docs / "added.md"
    added.write_text("# Added\n")
    main()
    second_detection = json.loads(
        (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "detection.json").read_text()
    )
    second_ast = json.loads(
        (tmp_path / "graphify-out" / "docs" / ".graphify-state" / "ast.json").read_text()
    )
    assert len(calls) == 2
    assert str(removed) not in second_detection["files"]["document"]
    assert str(added) in second_detection["files"]["document"]
    assert any(node["label"] == "after_change()" for node in second_ast["nodes"])
    assert not any(node["label"] == "before_change()" for node in second_ast["nodes"])
    capsys.readouterr()


def test_main_update_alias_uses_run_flow(monkeypatch, tmp_path):
    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({
        "profiles": {
            "platform-backend": {"kind": "code", "includes": ["src/**"], "excludes": []},
        }
    }))
    captured = []

    def fake_rebuild_code(path, *, follow_symlinks=False, profile=None, write_html=True, write_graphml=False):
        captured.append(profile)
        return True

    monkeypatch.setattr("graphify.watch._rebuild_code", fake_rebuild_code)
    monkeypatch.setattr(sys, "argv", ["graphify", "update", "code", str(tmp_path)])

    main()

    assert captured == ["platform-backend"]


def test_main_prepare_profile_requires_profile(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["graphify", "prepare-profile"])

    with pytest.raises(SystemExit, match="1"):
        main()


def test_main_prepare_profile_invokes_runner(monkeypatch, tmp_path):
    captured = {}

    def fake_prepare(path, *, profile=None, follow_symlinks=False, chunk_size=22, deep_mode=False):
        captured.update(
            path=path,
            profile=profile,
            follow_symlinks=follow_symlinks,
            chunk_size=chunk_size,
            deep_mode=deep_mode,
        )
        return {
            "metadata": {"profile_name": profile, "output_dir": str(tmp_path / "graphify-out" / profile)},
            "detection_path": tmp_path / "detection.json",
            "ast_path": tmp_path / "ast.json",
            "semantic_prep_path": tmp_path / "semantic-prep.json",
            "prompts_path": tmp_path / "prompts.json",
            "needs_semantic_extraction": True,
        }

    monkeypatch.setattr("graphify.multimodal.prepare_profile_run", fake_prepare)
    monkeypatch.setattr(
        sys,
        "argv",
        ["graphify", "prepare-profile", str(tmp_path), "--profile", "docs", "--chunk-size", "10", "--deep-mode"],
    )

    main()

    assert captured["path"] == Path(str(tmp_path))
    assert captured["profile"] == "docs"
    assert captured["chunk_size"] == 10
    assert captured["deep_mode"] is True


def test_main_finalize_profile_requires_semantic(monkeypatch):
    captured = {}

    def fake_finalize(
        path,
        *,
        profile=None,
        semantic_results_path=None,
        write_html=True,
        write_graphml=False,
        allow_partial=False,
        max_failed_chunks=None,
    ):
        captured["profile"] = profile
        captured["semantic_results_path"] = semantic_results_path
        return {
            "profile_name": profile,
            "graph_nodes": 0,
            "graph_edges": 0,
            "communities": 0,
            "expected_chunks": 0,
            "completed_chunks": 0,
            "failed_chunks": 0,
            "output_dir": Path("."),
        }

    monkeypatch.setattr("graphify.multimodal.finalize_profile_run", fake_finalize)
    monkeypatch.setattr(sys, "argv", ["graphify", "finalize-profile", "--profile", "docs"])

    main()

    assert captured["profile"] == "docs"
    assert captured["semantic_results_path"] is None


def test_main_profile_status_prints_one_json_object_without_writing(tmp_path, monkeypatch, capsys):
    from graphify.multimodal import prepare_profile_run

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"includes": ["docs/**"], "excludes": [], "purpose": "Docs"}}}))
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("guide\n")
    prepare_profile_run(tmp_path, profile="docs")
    before = {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(sys, "argv", ["graphify", "profile-status", str(tmp_path), "--profile", "docs"])

    main()

    output = capsys.readouterr().out
    assert output.count("\n") == 1
    assert json.loads(output)["missing"] == ["1"]
    after = {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_finalize_cli_names_first_run_partial_recovery_and_missing_chunks(tmp_path, monkeypatch, capsys):
    from graphify.multimodal import prepare_profile_run
    from graphify.orchestration import accept_result, reserve_attempt, worker_terminated

    (tmp_path / ".graphifyprofiles.json").write_text(json.dumps({"profiles": {"docs": {"includes": ["docs/**", "notes/**"], "excludes": [], "purpose": "Docs"}}}))
    for name in ("docs", "notes"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / f"{name}.md").write_text(f"{name} content\n")
    prepare_profile_run(tmp_path, profile="docs", chunk_size=1)
    attempt = reserve_attempt(tmp_path, "docs", 1, worker_id="cli-partial")
    staged = Path(attempt["staging_path"])
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(json.dumps({"nodes": [], "edges": [], "hyperedges": [], "input_tokens": 0, "output_tokens": 0}))
    accept_result(tmp_path, "docs", attempt["attempt_id"])
    worker_terminated(tmp_path, "docs", attempt["attempt_id"])
    monkeypatch.setattr(sys, "argv", ["graphify", "finalize-profile", str(tmp_path), "--profile", "docs", "--allow-partial", "--max-failed-chunks", "1", "--no-html"])

    main()

    output = capsys.readouterr().out
    assert "missing/recovery chunks: 2" in output
    assert "Canonical graph and index unchanged" in output
    assert "Recovery outputs written to" in output
    assert not (tmp_path / "graphify-out/docs/graph.json").exists()
    assert not (tmp_path / "graphify-out/index.json").exists()


def test_main_finalize_profile_invokes_runner(monkeypatch, tmp_path):
    captured = {}

    def fake_finalize(
        path,
        *,
        profile=None,
        semantic_results_path=None,
        write_html=True,
        write_graphml=False,
        allow_partial=False,
        max_failed_chunks=None,
    ):
        captured.update(
            path=path,
            profile=profile,
            semantic_results_path=semantic_results_path,
            write_html=write_html,
            write_graphml=write_graphml,
            allow_partial=allow_partial,
            max_failed_chunks=max_failed_chunks,
        )
        return {
            "profile_name": profile,
            "graph_nodes": 10,
            "graph_edges": 12,
            "communities": 2,
            "output_dir": tmp_path / "graphify-out" / profile,
            "expected_chunks": 0,
            "completed_chunks": 0,
            "failed_chunks": 0,
        }

    monkeypatch.setattr("graphify.multimodal.finalize_profile_run", fake_finalize)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "graphify",
            "finalize-profile",
            str(tmp_path),
            "--profile",
            "docs",
            "--semantic",
            "semantic.json",
            "--graphml",
            "--no-html",
        ],
    )

    main()

    assert captured["path"] == Path(str(tmp_path))
    assert captured["profile"] == "docs"
    assert captured["semantic_results_path"] == "semantic.json"
    assert captured["write_html"] is False
    assert captured["write_graphml"] is True
    assert captured["allow_partial"] is False
    assert captured["max_failed_chunks"] is None
