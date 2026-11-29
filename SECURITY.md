# Security Policy

## Deployment security and assurance requirements

These are acceptance requirements for deployments that process protected data. They describe controls and evidence to establish for the actual deployment; they do not claim that Graphify currently implements every control or complies with any particular law, standard, certification or accreditation. Deployments spanning the USA, UK, EU or other jurisdictions must identify and assess the obligations that apply to their data, sector and hosting context.

Before protected use, document the deployment owner, human and service principals, tenants, data classes and purposes, jurisdictions, hosting and processors, applicable obligations, control mapping and required approvals. Unresolved material requirements must block the affected capability. Risk exceptions must be explicit, scoped, time-limited and reviewed; they cannot waive legal or contractual obligations.

The baseline requirements are:

- Classify and minimize data from ingestion through derived graphs. Define residency, transfer, retention, deletion, logging and backup handling, including how deletion applies to caches, exports and restored backups.
- Authenticate human and service principals; enforce least privilege, tenant isolation, revocation, protected secrets and managed keys. A network location, shared header or model instruction is not an authorization boundary.
- Enforce prompt-injection, retrieval-integrity, output-handling, tool-authority and egress controls outside the model. Untrusted content cannot grant permissions; protected actions fail closed when identity, policy or required dependencies cannot be verified.
- Pin and track dependencies, record provenance and integrity, and test adverse paths in the deployed configuration. Maintain evidence for isolation, revocation, deletion, dependency failures, incident response and recovery.
- Maintain a control and evidence register with an owner, applicability, implementation status, tested revision and configuration, results and open gaps. Documentation or a passing health check alone is not proof of a control.

### Graphify scope and evidence

Graphify processes source code and documents, can ingest user-supplied URLs and media, creates derived graphs and reports, can support assistant-driven semantic extraction, and provides HTML and MCP outputs. Treat source files, media, graph labels and supplied semantic data as untrusted. Preserve source scope and provenance in derived outputs. HTML escaping and text formatting do not prevent prompt injection; the consuming runtime must enforce tool authority and egress independently.

For each deployment, verify path confinement, parser and download workload bounds, URL and redirect handling, safe HTML output, and output schemas. Local CLI and stdio use do not provide tenant isolation on a shared host. Integrations should pin a compatible Graphify revision and profile schema.

A targeted review dated 8 September 2026 examined CLI, profile and integration contracts. It was not a full repository security audit; graph generation, ingestion, model invocation and provider test suites were not run. Revalidate its conclusions against the exact source revision and deployed configuration before relying on them.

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
| URL fetch destination checks | `validate_url()` allows only `http` and `https`, rejects embedded credentials, fails closed on DNS failure, and blocks any DNS answer that is not globally routable. `safe_fetch()` connects only to the exact address set captured during validation; each redirect is validated and pinned before the next connection. HTTPS certificate validation and SNI retain the original URL hostname. Requests that would use a configured explicit or environment proxy fail before network access; destinations covered by `NO_PROXY` use the same pinned direct transport. The focused regression suite uses fake DNS, local HTTP/TLS fixtures, and guarded socket destinations. |
| Video URL destination checks | `download_audio()` routes yt-dlp extractor, follow-up, redirect, manifest, and fragment requests through Graphify's exclusive pinned request handler. Python 3.10 uses yt-dlp 2026.10.21; Python 3.11 and later use 2026.11.23. Other versions fail clearly. Only the reviewed native HTTP, HLS, DASH-segment, and F4M downloaders are accepted; all other downloader selections, including RTMP helpers, explicit external downloaders, and unsupported HLS playlists that would fall back to FFmpeg, are rejected before media download. Redirected HLS playlists retain their validated final URL as the base for relative segments. Active proxy routes fail before DNS or connection; bypass-listed destinations use the pinned handler. No stock-handler or external-process retry is retained. |
| Oversized downloads | `safe_fetch()` streams decoded responses and aborts at 50 MB; `safe_fetch_text()` defaults to 10 MB. Video downloads use a 1 GiB `yt-dlp` file-size limit and 30-second socket timeout by default; `GRAPHIFY_MAX_VIDEO_BYTES` can adjust the limit. These are per-file limits, not total processing-time limits. |
| Parser and media workloads | Detection validates positive-integer settings before processing. Defaults are 100 MiB general inputs, 1 GiB local media, 500 PDF pages, DOCX 256 MiB ZIP expansion / 10 million rendered characters, XLSX 512 MiB ZIP expansion / 100 sheets / 100,000 rows / 1 million cells / 20 million rendered characters, 40 million image pixels, 240-minute media duration, 900 seconds, and 512 MiB accounted working data per input. `GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES` overrides both Office expansion defaults. Unknown image dimensions and media durations fail closed. Rejected inputs are omitted before cache/prompt/provider handoff; Office sidecars and transcripts use atomic replacement. The time checks are cooperative and the accounted-data limit is not a hard RSS cap. |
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
- Local media probing: PyAV reads container metadata before Whisper is loaded; media frames are decoded by faster-whisper only after duration and size preflight
- watch mode: local filesystem events only (watchdog does not make network calls)
