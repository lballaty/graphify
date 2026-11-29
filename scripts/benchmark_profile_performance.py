#!/usr/bin/env python3
"""Reproduce grouped-profile detection and MCP search-index measurements offline."""
from __future__ import annotations

import argparse
import json
import platform
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

import networkx as nx

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graphify.pipeline import create_profile_detection_snapshot, detect_for_profile
from graphify.serve import _build_search_index, _score_nodes, _tokenize


FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "profile-performance"


def _median_seconds(fn, runs: int) -> float:
    samples = []
    for _ in range(runs):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Require local-only execution (mandatory).")
    parser.add_argument("--runs", type=int, default=11, help="Number of median samples (default: 11).")
    args = parser.parse_args()
    if not args.offline:
        parser.error("--offline is required; this benchmark never contacts a provider or downloads data")
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    fixture = json.loads((FIXTURE_DIR / "benchmark.json").read_text(encoding="utf-8"))
    profile_names = ["docs", "planning"]
    with tempfile.TemporaryDirectory(prefix="graphify-profile-performance-") as temp_dir:
        target = Path(temp_dir) / "target"
        shutil.copytree(FIXTURE_DIR / "target", target)

        import graphify.detect

        original_detect = graphify.detect.detect
        calls = {"independent": 0, "shared": 0}
        mode = "independent"

        def counted_detect(*args, **kwargs):
            calls[mode] += 1
            return original_detect(*args, **kwargs)

        graphify.detect.detect = counted_detect
        try:
            def independent_group():
                return {
                    name: detect_for_profile(target, profile=name)["detection"]
                    for name in profile_names
                }

            mode = "independent"
            independent_result = independent_group()
            independent_calls_per_group = calls["independent"]

            def shared_group():
                snapshot = create_profile_detection_snapshot(target)
                return {
                    name: detect_for_profile(
                        target,
                        profile=name,
                        detection_snapshot=snapshot,
                    )["detection"]
                    for name in profile_names
                }

            mode = "shared"
            shared_result = shared_group()
            shared_calls_per_group = calls["shared"]
            payloads_equal = independent_result == shared_result
            if not payloads_equal:
                raise SystemExit("Independent and shared profile detection payloads differ")

            calls.update(independent=0, shared=0)
            mode = "independent"
            independent_median = _median_seconds(independent_group, args.runs)
            mode = "shared"
            shared_median = _median_seconds(shared_group, args.runs)
            independent_calls_per_group = calls["independent"] / args.runs
            shared_calls_per_group = calls["shared"] / args.runs
        finally:
            graphify.detect.detect = original_detect

    labels = fixture["graph_labels"]
    queries = fixture["mcp_queries"]
    graph = nx.Graph()
    for number in range(2500):
        graph.add_node(
            f"node-{number:04d}",
            label=f"{labels[number % len(labels)]} component {number:04d}",
            source_file=f"fixture/{number % 6}.py",
        )
    index = _build_search_index(graph)

    def search(index_arg):
        return [
            _score_nodes(graph, _tokenize(query), index_arg)
            for query in queries
        ]

    unindexed_results = search(None)
    indexed_results = search(index)
    if unindexed_results != indexed_results:
        raise SystemExit("Indexed and unindexed MCP search results differ")

    other_graph = nx.Graph()
    for number in range(20):
        other_graph.add_node(
            f"other-{number:02d}",
            label=f"isolated profile label {number:02d}",
            source_file=f"other/{number}.md",
        )
    other_index = _build_search_index(other_graph)
    if not set(index["nodes"]).isdisjoint(other_index["nodes"]):
        raise SystemExit("Loaded graph indexes contain node ids from more than one graph")
    isolated_results = [
        _score_nodes(other_graph, _tokenize(query), other_index)
        for query in queries
    ]
    isolated_unindexed_results = [
        _score_nodes(other_graph, _tokenize(query))
        for query in queries
    ]
    if isolated_results != isolated_unindexed_results:
        raise SystemExit("The second graph's indexed and unindexed results differ")
    if any(node_id not in other_graph for result in isolated_results for _score, node_id in result):
        raise SystemExit("A loaded graph's search index leaked node ids into another graph")

    result = {
        "offline": True,
        "python": platform.python_version(),
        "runs": args.runs,
        "profile_detection": {
            "profiles_per_group": len(profile_names),
            "independent_raw_detect_calls_per_group": independent_calls_per_group,
            "shared_raw_detect_calls_per_group": shared_calls_per_group,
            "payloads_equal": payloads_equal,
            "independent_median_seconds": independent_median,
            "shared_median_seconds": shared_median,
        },
        "mcp_search": {
            "nodes": graph.number_of_nodes(),
            "queries": len(queries),
            "indexed_unindexed_results_equal": True,
            "second_graph_index_isolated": True,
            "unindexed_median_seconds": _median_seconds(lambda: search(None), args.runs),
            "indexed_median_seconds": _median_seconds(lambda: search(index), args.runs),
        },
    }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
