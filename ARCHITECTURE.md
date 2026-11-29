# Architecture

Graphify is a Python library and CLI exposed through skills for multiple coding assistants. Tree-sitter parsers extract code structure, NetworkX builds and clusters the graph, and assistant/model workflows provide semantic extraction for non-code material. Optional integrations include MCP over stdio, local watching, URL/media ingestion, and Neo4j export or push.

## Pipeline

```
detect()  →  extract()  →  build_graph()  →  cluster()  →  analyze()  →  report()  →  export()
```

The core extraction and graph stages communicate through plain Python dicts and NetworkX graphs. They persist graphs, reports, caches, manifests, and profile state under the target's `graphify-out/`; installer and ingestion commands also write to the locations the user explicitly selects.

## Module responsibilities

| Module | Function | Input → Output |
|--------|----------|----------------|
| `detect.py` | `collect_files(root)` | directory → `[Path]` filtered list |
| `extract.py` | `extract(path)` | file path → `{nodes, edges}` dict |
| `build.py` | `build_graph(extractions)` | list of extraction dicts → `nx.Graph` |
| `cluster.py` | `cluster(G)` | graph → graph with `community` attr on each node |
| `analyze.py` | `analyze(G)` | graph → analysis dict (god nodes, surprises, questions) |
| `report.py` | `render_report(G, analysis)` | graph + analysis → GRAPH_REPORT.md string |
| `export.py` | `export(G, out_dir, ...)` | graph → Obsidian vault, graph.json, graph.html, graph.svg |
| `index.py` | `register_graph_output(...)` | graph output dir → multi-graph index entry for profile/variant discovery |
| `profiles.py` | `load_graph_profiles(...)` | target root → validated named profile definitions |
| `discover.py` | `discover_profiles(...)` | target root → deterministic profile proposal and existing Graphify state |
| `pipeline.py` | profile pipeline helpers | detection → structural/semantic merge → shared graph outputs |
| `multimodal.py` | `prepare_profile_run / finalize_profile_run` | named profile → prompt/state artifacts or finalized outputs |
| `ingest.py` | `ingest(url, ...)` | URL → file saved to corpus dir |
| `cache.py` | `check_semantic_cache / save_semantic_cache` | files → (cached, uncached) split |
| `security.py` | validation and pinned URL transport | URL / graph path / label → pinned response, validated value, or raises |
| `workload_limits.py` | per-input resource policy | input metadata and configured ceilings → validated budget or a clear per-input rejection |
| `validate.py` | `validate_extraction(data)` | extraction dict → raises on schema errors |
| `serve.py` | `serve(graph_path)` | graph file path → MCP stdio server |
| `watch.py` | `watch(root, flag_path)` | directory → writes flag file on change |
| `benchmark.py` | `run_benchmark(graph_path)` | graph file → corpus vs subgraph token comparison |

## Extraction output schema

Every extractor returns:

```json
{
  "nodes": [
    {"id": "unique_string", "label": "human name", "source_file": "path", "source_location": "L42"}
  ],
  "edges": [
    {"source": "id_a", "target": "id_b", "relation": "calls|imports|uses|...", "confidence": "EXTRACTED|INFERRED|AMBIGUOUS"}
  ]
}
```

`validate.py` enforces this schema before `build_graph()` consumes it.

## Confidence labels

| Label | Meaning |
|-------|---------|
| `EXTRACTED` | Relationship is explicitly stated in the source (e.g., an import statement, a direct call) |
| `INFERRED` | Relationship is a reasonable deduction (e.g., call-graph second pass, co-occurrence in context) |
| `AMBIGUOUS` | Relationship is uncertain; flagged for human review in GRAPH_REPORT.md |

## Adding a new language extractor

1. Add a `extract_<lang>(path: Path) -> dict` function in `extract.py` following the existing pattern (tree-sitter parse → walk nodes → collect `nodes` and `edges` → call-graph second pass for INFERRED `calls` edges).
2. Register the file suffix in `extract()` dispatch and `collect_files()`.
3. Add the suffix to `CODE_EXTENSIONS` in `detect.py` and `_WATCHED_EXTENSIONS` in `watch.py`.
4. Add the tree-sitter package to `pyproject.toml` dependencies.
5. Add a fixture file to `tests/fixtures/` and tests to `tests/test_languages.py`.

## Security

The security helpers cover the URL fetch, MCP graph path, and display-label boundaries:

- URLs → `validate_url()` (http/https only) + pinned transport (captures public DNS answers and connects only to them; validates and repins every redirect)
- HTTPS → original URL hostname retained for SNI and certificate validation while the socket connects to the captured address
- Configured proxies → fail closed before network access when a request would use the proxy; `NO_PROXY` bypasses still use the pinned transport
- Video URLs → Python-version-specific yt-dlp pins and an exclusive Graphify request handler for extractor, follow-up, redirect, manifest, and fragment requests; only reviewed native HTTP, HLS, DASH-segment, and F4M downloaders are accepted, while RTMP helpers and other unreviewed selections, unsupported versions, active proxy routes, explicit external downloaders, and automatic FFmpeg fallbacks fail clearly; redirected HLS manifests retain their validated final URL for relative segments
- Fetched content → `safe_fetch()` / `safe_fetch_text()` (decoded-body size cap, timeout, HTTP status handling)
- Graph file paths → `validate_graph_path()` (must resolve inside `graphify-out/`)
- Node labels → `sanitize_label()` (strips control chars, caps 256 chars; HTML sinks escape separately)
- Embedded HTML graph data → script-safe JSON escaping; vis-network asset pinned with SRI
- Detected inputs → `workload_limits.py` validates byte, expansion, text, page, pixel, duration, elapsed-time, and accounted-data ceilings before cache or semantic-provider handoff; rejected inputs are skipped whole with a warning
- Office conversions and transcripts → sibling temporary file plus atomic replace, preserving the previous complete output if publication fails

These helpers do not establish data classification, tenant isolation, prompt-injection safety, or service authentication. Proxy routes are intentionally unsupported until a separately reviewed transport can enforce destination pinning through the proxy. The 900-second and 512-MiB budgets apply per input; time enforcement is cooperative and accounted working data is not a hard RSS limit. See `README.md` for defaults and overrides and `SECURITY.md` for the threat model and deployment requirements.

See `SECURITY.md` for the full threat model.

## Testing

The test suite is organized by feature areas under `tests/`. Run with:

```bash
pytest tests/ -q
```

Most tests use temporary directories and mocked network access. Tests that exercise installer or download boundaries should continue to mock external side effects; a passing unit suite is not a security certification.
