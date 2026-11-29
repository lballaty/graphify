"""Tests for serve.py - MCP graph query helpers (no mcp package required)."""
import json
from pathlib import Path
import pytest
import networkx as nx
from networkx.readwrite import json_graph

from graphify.serve import (
    _communities_from_graph,
    _score_nodes,
    _bfs,
    _dfs,
    _subgraph_to_text,
    _load_graph,
    _tokenize,
    _find_node,
    _fuzzy_node_ids,
    _build_search_index,
)


def _make_graph() -> nx.Graph:
    G = nx.Graph()
    G.add_node("n1", label="extract", source_file="extract.py", source_location="L10", community=0)
    G.add_node("n2", label="cluster", source_file="cluster.py", source_location="L5", community=0)
    G.add_node("n3", label="build", source_file="build.py", source_location="L1", community=1)
    G.add_node("n4", label="report", source_file="report.py", source_location="L1", community=1)
    G.add_node("n5", label="isolated", source_file="other.py", source_location="L1", community=2)
    G.add_edge("n1", "n2", relation="calls", confidence="INFERRED")
    G.add_edge("n2", "n3", relation="imports", confidence="EXTRACTED")
    G.add_edge("n3", "n4", relation="uses", confidence="EXTRACTED")
    return G


# --- _communities_from_graph ---

def test_communities_from_graph_basic():
    G = _make_graph()
    communities = _communities_from_graph(G)
    assert 0 in communities
    assert 1 in communities
    assert "n1" in communities[0]
    assert "n2" in communities[0]
    assert "n3" in communities[1]

def test_communities_from_graph_no_community_attr():
    G = nx.Graph()
    G.add_node("a", label="foo")  # no community attr
    communities = _communities_from_graph(G)
    assert communities == {}

def test_communities_from_graph_isolated():
    G = _make_graph()
    communities = _communities_from_graph(G)
    assert 2 in communities
    assert "n5" in communities[2]


# --- _score_nodes ---

def test_score_nodes_exact_label_match():
    G = _make_graph()
    scored = _score_nodes(G, ["extract"])
    nids = [nid for _, nid in scored]
    assert "n1" in nids
    assert scored[0][1] == "n1"  # highest score first

def test_score_nodes_no_match():
    G = _make_graph()
    scored = _score_nodes(G, ["xyzzy"])
    assert scored == []

def test_score_nodes_source_file_partial():
    G = _make_graph()
    # "cluster.py" contains "cluster" - should score 0.5 for source match
    scored = _score_nodes(G, ["cluster"])
    nids = [nid for _, nid in scored]
    assert "n2" in nids


# --- _bfs ---

def test_bfs_depth_1():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=1)
    assert "n1" in visited
    assert "n2" in visited  # direct neighbor
    assert "n3" not in visited  # 2 hops away

def test_bfs_depth_2():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=2)
    assert "n3" in visited  # n1 -> n2 -> n3

def test_bfs_disconnected():
    G = _make_graph()
    visited, edges = _bfs(G, ["n5"], depth=3)
    assert visited == {"n5"}  # isolated node

def test_bfs_returns_edges():
    G = _make_graph()
    visited, edges = _bfs(G, ["n1"], depth=1)
    assert len(edges) >= 1
    assert any(u == "n1" or v == "n1" for u, v in edges)


# --- _dfs ---

def test_dfs_depth_1():
    G = _make_graph()
    visited, edges = _dfs(G, ["n1"], depth=1)
    assert "n1" in visited
    assert "n2" in visited
    assert "n3" not in visited

def test_dfs_full_chain():
    G = _make_graph()
    visited, edges = _dfs(G, ["n1"], depth=5)
    assert {"n1", "n2", "n3", "n4"}.issubset(visited)


# --- _subgraph_to_text ---

def test_subgraph_to_text_contains_labels():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "extract" in text
    assert "cluster" in text

def test_subgraph_to_text_truncates():
    G = _make_graph()
    # Very small budget forces truncation
    text = _subgraph_to_text(G, {"n1", "n2", "n3", "n4"}, [("n1", "n2")], token_budget=1)
    assert "truncated" in text

def test_subgraph_to_text_edge_included():
    G = _make_graph()
    text = _subgraph_to_text(G, {"n1", "n2"}, [("n1", "n2")])
    assert "EDGE" in text
    assert "calls" in text


# --- _load_graph ---

def test_load_graph_roundtrip(tmp_path):
    from unittest.mock import patch
    G = _make_graph()
    data = json_graph.node_link_data(G, edges="links")
    p = tmp_path / "graph.json"
    p.write_text(json.dumps(data))
    # validate_graph_path is tested separately; here we test parse correctness
    with patch("graphify.serve.validate_graph_path", return_value=p):
        G2 = _load_graph(str(p))
    assert G2.number_of_nodes() == G.number_of_nodes()
    assert G2.number_of_edges() == G.number_of_edges()


# --- _tokenize ---

def test_tokenize_camelcase():
    assert _tokenize("getUserID") == ["get", "user", "id"]

def test_tokenize_snake_and_dots():
    assert _tokenize("parse_html.node") == ["parse", "html", "node"]

def test_tokenize_empty():
    assert _tokenize("") == []


# --- _score_nodes: importance + word-aware ---

def test_score_nodes_importance_boost_ranks_hub_first():
    # Two nodes match "client" equally on the term; the higher-degree hub wins.
    G = nx.Graph()
    G.add_node("hub", label="client", source_file="client.py")
    G.add_node("leaf", label="clientHelper", source_file="helper.py")
    for i in range(5):
        G.add_node(f"x{i}", label=f"node{i}")
        G.add_edge("hub", f"x{i}")
    scored = _score_nodes(G, ["client"])
    assert scored[0][1] == "hub"

def test_score_nodes_camelcase_token_match():
    G = nx.Graph()
    G.add_node("n1", label="getUserId", source_file="a.py")
    scored = _score_nodes(G, _tokenize("user"))
    assert scored and scored[0][1] == "n1"

def test_score_nodes_substring_fallback_still_matches():
    # "ser" is a substring of "user" but not a word token; still a (weak) hit.
    G = nx.Graph()
    G.add_node("n1", label="user", source_file="a.py")
    scored = _score_nodes(G, ["ser"])
    assert scored and scored[0][1] == "n1"

def test_score_nodes_empty_terms():
    assert _score_nodes(_make_graph(), []) == []

def test_cached_search_index_preserves_query_results():
    G = _make_graph()
    search_index = _build_search_index(G)
    terms = _tokenize("clustr")
    assert _score_nodes(G, terms, search_index) == _score_nodes(G, terms)
    assert _fuzzy_node_ids(G, terms, vocab=search_index["vocab"]) == _fuzzy_node_ids(G, terms)
    assert _find_node(G, "clustr", search_index) == _find_node(G, "clustr")


def test_profile_performance_fixture_queries_are_equal_and_indexes_stay_graph_scoped():
    fixture_path = (
        Path(__file__).parent
        / "fixtures"
        / "profile-performance"
        / "benchmark.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    labels = fixture["graph_labels"]
    queries = fixture["mcp_queries"]
    first = nx.Graph()
    for number in range(2500):
        first.add_node(
            f"first-{number:04d}",
            label=f"{labels[number % len(labels)]} component {number:04d}",
            source_file=f"fixture/{number % 6}.py",
        )
    first_index = _build_search_index(first)
    for query in queries:
        terms = _tokenize(query)
        assert _score_nodes(first, terms, first_index) == _score_nodes(first, terms)

    second = nx.Graph()
    for number in range(20):
        second.add_node(
            f"second-{number:02d}",
            label=f"isolated profile label {number:02d}",
            source_file=f"other/{number}.md",
        )
    second_index = _build_search_index(second)
    assert second_index is not first_index
    assert set(first_index["nodes"]).isdisjoint(second_index["nodes"])
    for query in queries:
        terms = _tokenize(query)
        indexed = _score_nodes(second, terms, second_index)
        assert indexed == _score_nodes(second, terms)
        assert all(node_id in second for _score, node_id in indexed)


# --- _find_node: ranked ---

def test_find_node_exact_before_token_match():
    G = nx.Graph()
    G.add_node("n1", label="client", source_file="a.py")
    G.add_node("n2", label="asyncClient", source_file="b.py")
    matches = _find_node(G, "client")
    assert matches[0] == "n1"  # exact label match ranks ahead of token match


# --- _subgraph_to_text: confidence ordering ---

def test_subgraph_to_text_orders_extracted_before_inferred():
    G = nx.Graph()
    for n in ("a", "b", "c"):
        G.add_node(n, label=n)
    G.add_edge("a", "b", relation="calls", confidence="INFERRED")
    G.add_edge("a", "c", relation="imports", confidence="EXTRACTED")
    text = _subgraph_to_text(G, {"a", "b", "c"}, [("a", "b"), ("a", "c")])
    edge_lines = [ln for ln in text.splitlines() if ln.startswith("EDGE")]
    assert "EXTRACTED" in edge_lines[0]  # trustworthy edge rendered first
    assert "INFERRED" in edge_lines[1]

def test_load_graph_missing_file(tmp_path):
    graphify_dir = tmp_path / "graphify-out"
    graphify_dir.mkdir()
    with pytest.raises(SystemExit):
        _load_graph(str(graphify_dir / "nonexistent.json"))


# --- accuracy fixes: stemming, dampened boost, relevance-ordered render, ratio ---

def test_score_nodes_prefix_stem_match():
    # query term 'detection' should match a node whose token is 'detect'
    G = nx.Graph()
    G.add_node("n1", label="detect_incremental", source_file="detect.py")
    scored = _score_nodes(G, _tokenize("detection"))
    assert scored and scored[0][1] == "n1"

def test_score_nodes_specific_exact_beats_weakly_matched_hub():
    # Regression guard for the degree-boost bug: an exact-token match on a specific
    # low-degree node must outrank a high-degree hub that only prefix-matches.
    G = nx.Graph()
    G.add_node("specific", label="permissions", source_file="perms.py")            # exact token
    G.add_node("hub", label="permission_manager_service", source_file="core.py")   # prefix only
    for i in range(20):
        G.add_node(f"x{i}", label=f"n{i}")
        G.add_edge("hub", f"x{i}")
    scored = _score_nodes(G, ["permissions"])
    assert scored[0][1] == "specific"

def test_subgraph_to_text_relevance_orders_over_degree():
    # With terms, a query-relevant low-degree node renders before an irrelevant hub.
    G = nx.Graph()
    G.add_node("hub", label="index", source_file="index.md")
    G.add_node("rel", label="readTextFile", source_file="fs.md")
    for i in range(10):
        G.add_node(f"x{i}", label=f"n{i}")
        G.add_edge("hub", f"x{i}")
    text = _subgraph_to_text(G, {"hub", "rel"}, [], token_budget=2000, terms=["read"])
    node_lines = [ln for ln in text.splitlines() if ln.startswith("NODE")]
    assert "readTextFile" in node_lines[0]

def test_subgraph_to_text_budget_uses_four_chars_per_token():
    G = nx.Graph()
    for i in range(200):
        G.add_node(f"n{i}", label=f"node_number_{i}", source_file=f"f{i}.py")
    text = _subgraph_to_text(G, {f"n{i}" for i in range(200)}, [], token_budget=100)
    assert "truncated" in text
    body = text.split("\n... (truncated")[0]
    assert len(body) <= 100 * 4


# --- difflib fuzzy fallback (typo-tolerant search) ---

def test_fuzzy_node_ids_matches_typo():
    G = nx.Graph()
    G.add_node("n1", label="extract", source_file="a.py")
    assert _fuzzy_node_ids(G, ["extrac"]) == ["n1"]

def test_fuzzy_not_used_when_exact_match_exists():
    # When _score_nodes finds an exact hit, that node ranks first; fuzzy is a
    # last resort, so a real term never falls through to fuzzy.
    G = nx.Graph()
    G.add_node("n1", label="cluster", source_file="a.py")
    G.add_node("n2", label="cluster_typo_neighbor", source_file="b.py")
    scored = _score_nodes(G, ["cluster"])
    assert scored and scored[0][1] == "n1"

def test_find_node_fuzzy_fallback_on_near_miss():
    G = nx.Graph()
    G.add_node("n1", label="cluster", source_file="a.py")
    # 'clustr' has no exact/token/substring hit -> fuzzy fallback returns cluster
    assert _find_node(G, "clustr") == ["n1"]

def test_fuzzy_node_ids_empty_inputs():
    assert _fuzzy_node_ids(_make_graph(), []) == []
    assert _fuzzy_node_ids(nx.Graph(), ["anything"]) == []
