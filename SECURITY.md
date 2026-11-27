# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 0.3.x   | Yes       |
| < 0.3   | No        |

## Reporting a Vulnerability

**Do not open a public GitHub issue for security vulnerabilities.**

Report security issues via GitHub's private vulnerability reporting, or email the maintainer directly. Please include:

- Description of the vulnerability
- Steps to reproduce
- Potential impact
- Suggested fix (if any)

We will acknowledge receipt within 48 hours and aim to release a fix within 7 days for critical issues.

## Security Model

graphify is primarily a **local development tool**. It supports multiple coding assistants and an optional local MCP stdio server. Its Python library does not call a semantic model itself, but assistant-driven semantic extraction can send selected corpus content to the configured model provider. Network activity also occurs during explicit URL ingestion, video URL downloads through `yt-dlp`, optional Neo4j pushes, and when the generated HTML viewer fetches its pinned vis-network asset from unpkg. Treat these data destinations as deployment choices that must be approved for the corpus.

### Threat Surface

| Vector | Mitigation |
|--------|-----------|
| URL fetch destination checks | `security.validate_url()` allows only `http` and `https`, rejects embedded credentials, fails closed on DNS failure, and blocks resolved addresses that are not globally routable. Redirect targets are re-validated. **DNS is resolved once for validation and again by urllib when connecting, so DNS rebinding is not prevented.** The `yt-dlp` media path uses its own network stack and does not inherit `safe_fetch()` redirect or address checks. Do not expose URL fetching as a service without an egress firewall or a transport that pins the validated address. |
| Oversized downloads | `safe_fetch()` streams responses and aborts at 50 MB; `safe_fetch_text()` defaults to 10 MB. Video downloads use a 1 GiB `yt-dlp` file-size limit and 30-second socket timeout by default; `GRAPHIFY_MAX_VIDEO_BYTES` can adjust the limit. These are per-file limits, not total processing-time limits. |
| Non-2xx HTTP responses | `safe_fetch()` raises `HTTPError` on non-2xx status codes - error pages are not silently treated as content. |
| Path traversal in MCP server | `security.validate_graph_path()` resolves paths and requires them to be inside `graphify-out/`. Also requires the `graphify-out/` directory to exist. |
| XSS in graph HTML output | Graph data embedded in script elements is JSON-serialized with `<`, `>` and `&` escaped, preventing a literal `</script>` break-out. User-controlled values shown through `innerHTML` are HTML-escaped. The viewer loads vis-network 10.1.5 from unpkg with a pinned SHA-384 Subresource Integrity hash; the viewer therefore still makes a browser network request. |
| Prompt injection via graph content | MCP output strips control characters from labels and formats graph data as text, but labels and source-derived content remain untrusted instructions. This formatting does not prevent prompt injection. The consuming assistant/runtime must enforce tool authority and egress independently. |
| YAML frontmatter injection | `_yaml_str()` escapes backslashes, double quotes, and newlines before embedding user-controlled strings (webpage titles, query questions) in YAML frontmatter. |
| Encoding crashes on source files | All tree-sitter byte slices decoded with `errors="replace"` - non-UTF-8 source files degrade gracefully instead of crashing extraction. |
| Symlink traversal | `os.walk(..., followlinks=False)` is explicit throughout `detect.py`. |
| Corrupted graph.json | `_load_graph()` in `serve.py` wraps `json.JSONDecodeError` and prints a clear recovery message instead of crashing. |

### What graphify does NOT do

- Does not run a network listener (MCP server communicates over stdio only)
- Does not execute code from source files (tree-sitter parses ASTs - no eval/exec)
- Does not use `shell=True` in any subprocess call
- Does not persist Neo4j authentication credentials in graph outputs (credentials may be supplied to the optional live push operation)

### Optional network calls

- `ingest` subcommand: fetches URLs explicitly provided by the user
- video URL downloads: `yt-dlp` retrieves audio from the supplied URL
- optional Neo4j push: connects to the configured Neo4j endpoint
- opening `graph.html`: fetches the pinned vis-network script from unpkg
- assistant-driven semantic extraction: the assistant/model provider may receive the selected corpus content
- PDF extraction: reads local files only (pypdf does not make network calls)
- watch mode: local filesystem events only (watchdog does not make network calls)
