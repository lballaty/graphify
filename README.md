# graphify

Security and deployment requirements: [SECURITY.md](SECURITY.md). The policy describes required controls and open evidence; it is not a claim of completed compliance.

[English](README.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja-JP.md) | [한국어](README.ko-KR.md)

[![CI](https://github.com/safishamsi/graphify/actions/workflows/ci.yml/badge.svg?branch=v3)](https://github.com/safishamsi/graphify/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/graphifyy)](https://pypi.org/project/graphifyy/)
[![Downloads](https://static.pepy.tech/badge/graphifyy/month)](https://pepy.tech/project/graphifyy)
[![Sponsor](https://img.shields.io/badge/sponsor-safishamsi-ea4aaa?logo=github-sponsors)](https://github.com/sponsors/safishamsi)

**An AI coding assistant skill.** Type `/graphify` in Claude Code, Codex, OpenCode, Cursor, Gemini CLI, GitHub Copilot CLI, Aider, OpenClaw, Factory Droid, or Trae - it reads your files, builds a knowledge graph, and gives you back structure you didn't know was there. Understand a codebase faster. Find the "why" behind architectural decisions.

Fully multimodal. Drop in code, PDFs, markdown, screenshots, diagrams, whiteboard photos, images in other languages, or video and audio files - graphify extracts concepts and relationships from all of it and connects them into one graph. Videos are transcribed with Whisper using a domain-aware prompt derived from your corpus. 20 languages supported via tree-sitter AST (Python, JS, TS, Go, Rust, Java, C, C++, Ruby, C#, Kotlin, Scala, PHP, Swift, Lua, Zig, PowerShell, Elixir, Objective-C, Julia).

> Andrej Karpathy keeps a `/raw` folder where he drops papers, tweets, screenshots, and notes. graphify is the answer to that problem - 71.5x fewer tokens per query vs reading the raw files, persistent across sessions, honest about what it found vs guessed.

```text
Claude/OpenCode/OpenClaw/Droid: /graphify .
Codex: $graphify .
```

```
graphify-out/
├── graph.html       interactive graph - click nodes, search, filter by community
├── GRAPH_REPORT.md  god nodes, surprising connections, suggested questions
├── graph.json       persistent graph - query weeks later without re-reading
├── index.json       graph registry - points assistants to the default graph output
└── cache/           SHA256 cache - re-runs only process changed files
```

Add a `.graphifyignore` file to exclude folders you don't want in the graph:

```
# .graphifyignore
vendor/
node_modules/
dist/
*.generated.py
```

Same syntax as `.gitignore`. Patterns match against file paths relative to the folder you run graphify on.
These exclusions apply to rebuild paths too, including code-only refreshes such as `--watch`.

## How it works

graphify runs in three passes. First, a deterministic AST pass extracts structure from code files (classes, functions, imports, call graphs, docstrings, rationale comments) with no LLM needed. Second, video and audio files are transcribed locally with faster-whisper using a domain-aware prompt derived from corpus god nodes — transcripts are cached so re-runs are instant. Third, Claude subagents run in parallel over docs, papers, images, and transcripts to extract concepts, relationships, and design rationale. The results are merged into a NetworkX graph, clustered with Leiden community detection, and exported as interactive HTML, queryable JSON, and a plain-language audit report.

**Clustering is graph-topology-based — no embeddings.** Leiden finds communities by edge density. The semantic similarity edges that Claude extracts (`semantically_similar_to`, marked INFERRED) are already in the graph, so they influence community detection directly. The graph structure is the similarity signal — no separate embedding step or vector database needed.

Every relationship is tagged `EXTRACTED` (found directly in source), `INFERRED` (reasonable inference, with a confidence score), or `AMBIGUOUS` (flagged for review). You always know what was found vs guessed.

## Install

**Requires:** Python 3.10+ and one of: [Claude Code](https://claude.ai/code), [Codex](https://openai.com/codex), [OpenCode](https://opencode.ai), [Cursor](https://cursor.com), [Gemini CLI](https://github.com/google-gemini/gemini-cli), [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli), [Aider](https://aider.chat), [OpenClaw](https://openclaw.ai), [Factory Droid](https://factory.ai), or [Trae](https://trae.ai)

```bash
pip install graphifyy && graphify install
```

> **Official package:** The PyPI package is named `graphifyy` (install with `pip install graphifyy`). Other packages named `graphify*` on PyPI are not affiliated with this project. The only official repository is [safishamsi/graphify](https://github.com/safishamsi/graphify). The CLI and skill command are still `graphify`.

### Platform support

| Platform | Install command |
|----------|----------------|
| Claude Code (Linux/Mac) | `graphify install` |
| Claude Code (Windows) | `graphify install` (auto-detected) or `graphify install --platform windows` |
| Codex | `graphify install --platform codex` |
| OpenCode | `graphify install --platform opencode` |
| GitHub Copilot CLI | `graphify install --platform copilot` |
| Aider | `graphify install --platform aider` |
| OpenClaw | `graphify install --platform claw` |
| Factory Droid | `graphify install --platform droid` |
| Trae | `graphify install --platform trae` |
| Trae CN | `graphify install --platform trae-cn` |
| Gemini CLI | `graphify install --platform gemini` |
| Cursor | `graphify cursor install` |

Codex users also need `multi_agent = true` under `[features]` in `~/.codex/config.toml` for parallel extraction. Factory Droid uses the `Task` tool for parallel subagent dispatch. OpenClaw and Aider use sequential extraction (parallel agent support is still early on those platforms). Trae uses the Agent tool for parallel subagent dispatch and does **not** support PreToolUse hooks — AGENTS.md is the always-on mechanism.

Then open your AI coding assistant and type:

```
/graphify .
```

Note: Codex uses `$` instead of `/` for skill calling, so type `$graphify .` instead.

### Direct CLI usage

Graphify can also be used directly against any target repo or directory path:

```bash
graphify build-profiles /path/to/repo
graphify build-profiles /path/to/repo --accept-proposal
graphify build-profiles /path/to/repo --accept-proposal --rename core=runtime
graphify discover-profiles /path/to/repo
graphify discover-profiles /path/to/repo --rename core=runtime
graphify discover-profiles /path/to/repo --write
graphify discover-profiles /path/to/repo --write --rename core=runtime
graphify discover-profiles /path/to/repo --proposal-file /tmp/reviewed-profiles.json --write
graphify discover-profiles /path/to/repo --rediscover
graphify run code /path/to/repo
graphify run docs /path/to/repo
graphify run all /path/to/repo
graphify rebuild-code /path/to/repo
graphify rebuild-code /path/to/repo --profile core
graphify rebuild-code /path/to/repo --profile training --graphml
graphify prepare-profile /path/to/repo --profile platform-docs --deep-mode
graphify finalize-profile /path/to/repo --profile platform-docs --semantic /tmp/platform-docs-semantic.json
python3 -m graphify.watch /path/to/repo --profile core
```

These commands always write outputs into the target path's own `graphify-out/` directory.
Graphify also writes `graphify-out/README.md` in the target repo, describing what the generated files are, how assistants should use `index.json`, and how the outputs can be refreshed later.

Recommended multi-profile flow:

1. Point Graphify at a target repo root and inspect the initial proposal:
   `graphify discover-profiles /path/to/repo`
2. Review that proposal with the assistant and the user before writing anything for complex repos.
   The heuristic output is only a first draft. For monorepos and large mixed codebases, use the analysis step to decide:
   - which directories should become separate profiles
   - which directories should be merged into one profile
   - which paths should be excluded from graphing
   - whether proposed names like `core` should be renamed to repo-specific names like `platform-backend`, `platform-ui`, or `docs-reader`
3. If the proposal needs edits to profile boundaries, create a reviewed JSON file using the documented `.graphifyprofiles.json` shape, then preview and persist it explicitly:
   `graphify discover-profiles /path/to/repo --proposal-file /path/to/reviewed-profiles.json`
   `graphify discover-profiles /path/to/repo --proposal-file /path/to/reviewed-profiles.json --write`
   If the heuristic proposal is already acceptable, persist only that configuration:
   `graphify discover-profiles /path/to/repo --write`
   If you want to rename the proposed profiles before saving them, add one or more rename overrides:
   `graphify discover-profiles /path/to/repo --write --rename core=runtime --rename training=model-training`
4. Build the saved code profiles as a separate action:
   `graphify build-profiles /path/to/repo`
5. For scripts that intentionally accept heuristic boundaries and need one command to save and build on a fresh root, opt in explicitly:
   `graphify build-profiles /path/to/repo --accept-proposal`
   `graphify build-profiles /path/to/repo --accept-proposal --rename core=runtime`
6. Rebuild individual graph views later as needed:
   `graphify rebuild-code /path/to/repo --profile core`
   `graphify rebuild-code /path/to/repo --profile training`
7. For a grouped refresh once saved profile metadata is in place, use the higher-level commands:
   `graphify run code /path/to/repo`
   `graphify run docs /path/to/repo`
   `graphify run all /path/to/repo`
   `graphify update all /path/to/repo`
   `run code` refreshes saved code-oriented profiles, `run docs` prepares docs/mixed/planning profiles and finalizes them when semantic results are supplied, and `run all` processes both groups independently so one missing or failed group does not prevent the other from running.
8. For multimodal-heavy profiles, prepare the profile-scoped run state and semantic prompt artifacts first:
   `graphify prepare-profile /path/to/repo --profile platform-docs --deep-mode`
   This writes `detection.json`, `ast.json`, semantic cache/chunk state, and `semantic-prompts.json` under `graphify-out/<profile>/.graphify-state/`.
   It also writes per-chunk prompt files under `graphify-out/<profile>/.graphify-state/semantic-prompts/` and creates the default result-drop directory `graphify-out/<profile>/.graphify-state/semantic-results/`.
9. After semantic extraction results are available, finalize the prepared profile run:
   `graphify finalize-profile /path/to/repo --profile platform-docs --semantic /tmp/platform-docs-semantic.json`
   or point at a directory of batch-result JSON files:
   `graphify finalize-profile /path/to/repo --profile platform-docs --semantic /tmp/platform-docs-batches`
   If you placed JSON batch results into the default `semantic-results/` directory, `--semantic` can be omitted:
   `graphify finalize-profile /path/to/repo --profile platform-docs`
   The semantic input can be one merged payload, a list of chunk payloads, or a directory of JSON batch files.
10. If some semantic batches timed out or failed, you can still finalize with the original Graphify failure policy:
   `graphify finalize-profile /path/to/repo --profile platform-docs --semantic /tmp/platform-docs-batches --allow-partial --max-failed-chunks 2`
   This keeps partial success explicit instead of silently ignoring missing chunks.

`discover-profiles` always prints one JSON object to stdout. It is read-only unless `--write` is supplied; `--write` saves only `.graphifyprofiles.json`, never graph outputs. `--proposal-file FILE` validates a reviewed config before preview or persistence, requires a nonempty `profiles` object, and rejects malformed input before writing. For safety, an empty profile list cannot be persisted.

If the target repo already has `.graphifyprofiles.json` and/or `graphify-out/index.json`, Graphify detects and preserves that state. Use `discover-profiles --rediscover` to inspect fresh heuristic candidates even when saved profiles exist; it is read-only unless combined with `--write`, and does not delete old graph outputs or index entries.

**Command behavior change:** on a fresh root, `build-profiles PATH` now prints a proposal, writes nothing, and exits with status 2 so callers can require review. Previously documented bare `build-profiles` and `build-profiles --rename` flows no longer save or generate outputs. Use `discover-profiles --write` followed by a separate build, or explicitly opt into the previous one-command heuristic behavior with `build-profiles PATH --accept-proposal` (and optional `--rename`). With an existing config, `build-profiles` reuses only `kind=code` profiles and names skipped non-code profiles with the next grouped command.

For complex repos, the intended workflow is assistant-guided review before `--write` or `build-profiles`. This matters when a dominant subtree can hide important internal boundaries such as AI backends, edge functions, database/schema areas, Flutter or other frontends, and large testing surfaces.

`build-profiles` uses the fast code-only rebuild path. Documentation-heavy or mixed multimodal profiles are prepared and finalized by `run docs`, `run all`, or the profile-scoped `prepare-profile` / `finalize-profile` commands.

### Make your assistant always use the graph (recommended)

After building a graph, run this once in your project:

| Platform | Command |
|----------|---------|
| Claude Code | `graphify claude install` |
| Codex | `graphify codex install` |
| OpenCode | `graphify opencode install` |
| GitHub Copilot CLI | `graphify copilot install` |
| Aider | `graphify aider install` |
| OpenClaw | `graphify claw install` |
| Factory Droid | `graphify droid install` |
| Trae | `graphify trae install` |
| Trae CN | `graphify trae-cn install` |
| Cursor | `graphify cursor install` |
| Gemini CLI | `graphify gemini install` |

**Claude Code** does two things: writes a `CLAUDE.md` section telling Claude to read `graphify-out/index.json` first when present, then `graphify-out/GRAPH_REPORT.md`, before answering architecture questions, and installs a **PreToolUse hook** (`settings.json`) that fires before every Glob and Grep call. If a knowledge graph exists, Claude sees: _"graphify: Knowledge graph exists. Read GRAPH_REPORT.md for god nodes and community structure before searching raw files."_ — so Claude navigates via the graph instead of grepping through every file.

**Codex** writes to `AGENTS.md` and also installs a **PreToolUse hook** in `.codex/hooks.json` that fires before every Bash tool call — same always-on mechanism as Claude Code.

**OpenCode** writes to `AGENTS.md` and also installs a **`tool.execute.before` plugin** (`.opencode/plugins/graphify.js` + `opencode.json` registration) that fires before bash tool calls and injects the graph reminder into tool output when the graph exists.

**Cursor** writes `.cursor/rules/graphify.mdc` with `alwaysApply: true` — Cursor includes it in every conversation automatically, no hook needed.

**Gemini CLI** copies the skill to `~/.gemini/skills/graphify/SKILL.md`, writes a `GEMINI.md` section, and installs a `BeforeTool` hook in `.gemini/settings.json` that fires before file-read tool calls — same always-on mechanism as Claude Code.

**Aider and OpenClaw, Factory Droid, Trae** write the same rules to `AGENTS.md` in your project root. These platforms don't support tool hooks, so AGENTS.md is the always-on mechanism.

**GitHub Copilot CLI** copies the skill to `~/.copilot/skills/graphify/SKILL.md`. Run `graphify copilot install` to set it up.

Uninstall with the matching uninstall command (e.g. `graphify claude uninstall`).

**Always-on vs explicit trigger — what's the difference?**

The always-on hook surfaces the graph outputs: `graphify-out/index.json` when present, plus `GRAPH_REPORT.md` as the one-page summary of god nodes, communities, and surprising connections. Your assistant should use the index to locate the current graph, then read the report before searching files. That covers most everyday questions.

`/graphify query`, `/graphify path`, and `/graphify explain` go deeper: they traverse the raw `graph.json` hop by hop, trace exact paths between nodes, and surface edge-level detail (relation type, confidence score, source location). Use them when you want a specific question answered from the graph rather than a general orientation. In Codex, use the same commands with the `$graphify` trigger.

Think of it this way: the always-on hook gives your assistant a map. The `/graphify` commands let it navigate the map precisely.

## Using `graph.json` with an LLM

`graph.json` is not meant to be pasted into a prompt all at once. The useful
workflow is:

1. Start with `graphify-out/GRAPH_REPORT.md` for the high-level overview.
2. Use `graphify query` to pull a smaller subgraph for the specific question
   you want to answer.
3. Give that focused output to your assistant instead of dumping the full raw
   corpus.

For example, after running graphify on a project:

```bash
graphify query "show the auth flow" --graph graphify-out/graph.json
graphify query "what connects DigestAuth to Response?" --graph graphify-out/graph.json
```

The output includes node labels, edge types, confidence tags, source files, and
source locations. That makes it a good intermediate context block for an LLM:

```text
Use this graph query output to answer the question. Prefer the graph structure
over guessing, and cite the source files when possible.
```

If your assistant supports tool calling or MCP, use the graph directly instead
of pasting text. graphify can expose `graph.json` as an MCP server:

```bash
python -m graphify.serve graphify-out/graph.json
```

That gives the assistant structured graph access for repeated queries such as
`query_graph`, `get_node`, `get_neighbors`, and `shortest_path`.

<details>
<summary>Manual install (curl)</summary>

```bash
mkdir -p ~/.claude/skills/graphify
curl -fsSL https://raw.githubusercontent.com/safishamsi/graphify/v3/graphify/skill.md \
  > ~/.claude/skills/graphify/SKILL.md
```

Add to `~/.claude/CLAUDE.md`:

```
- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, invoke the Skill tool with `skill: "graphify"` before doing anything else.
```

</details>

## Usage

```
/graphify                          # run on current directory
/graphify ./raw                    # run on a specific folder
/graphify ./raw --mode deep        # more aggressive INFERRED edge extraction
/graphify ./raw --update           # re-extract only changed files, merge into existing graph
/graphify ./raw --directed          # build directed graph (preserves edge direction: source→target)
/graphify ./raw --cluster-only     # rerun clustering on existing graph, no re-extraction
/graphify ./raw --no-viz           # skip HTML, just produce report + JSON
/graphify ./raw --obsidian                          # also generate Obsidian vault (opt-in)
/graphify ./raw --obsidian --obsidian-dir ~/vaults/myproject  # write vault to a specific directory

/graphify add https://arxiv.org/abs/1706.03762        # fetch a paper, save, update graph
/graphify add https://x.com/karpathy/status/...       # fetch a tweet
/graphify add https://www.youtube.com/watch?v=...     # download audio, transcribe, add to graph
/graphify add https://... --author "Name"             # tag the original author
/graphify add https://... --contributor "Name"        # tag who added it to the corpus

/graphify query "what connects attention to the optimizer?"
/graphify query "what connects attention to the optimizer?" --dfs   # trace a specific path
/graphify query "what connects attention to the optimizer?" --budget 1500  # cap at N tokens
/graphify path "DigestAuth" "Response"
/graphify explain "SwinTransformer"

/graphify ./raw --watch            # auto-sync graph as files change (code: instant, docs: notifies you)
/graphify ./raw --wiki             # build agent-crawlable wiki (index.md + article per community)
/graphify ./raw --svg              # export graph.svg
/graphify ./raw --graphml          # export graph.graphml (Gephi, yEd)
/graphify ./raw --neo4j            # generate cypher.txt for Neo4j
/graphify ./raw --neo4j-push bolt://localhost:7687    # push directly to a running Neo4j instance
/graphify ./raw --mcp              # start MCP stdio server

# git hooks - platform-agnostic, rebuild graph on commit and branch switch
graphify hook install
graphify hook uninstall
graphify hook status

# always-on assistant instructions - platform-specific
graphify claude install            # CLAUDE.md + PreToolUse hook (Claude Code)
graphify claude uninstall
graphify codex install             # AGENTS.md (Codex)
graphify opencode install          # AGENTS.md + tool.execute.before plugin (OpenCode)
graphify cursor install            # .cursor/rules/graphify.mdc (Cursor)
graphify cursor uninstall
graphify gemini install            # GEMINI.md + BeforeTool hook (Gemini CLI)
graphify gemini uninstall
graphify copilot install           # skill file (GitHub Copilot CLI)
graphify copilot uninstall
graphify aider install             # AGENTS.md (Aider)
graphify aider uninstall
graphify claw install              # AGENTS.md (OpenClaw)
graphify droid install             # AGENTS.md (Factory Droid)
graphify trae install              # AGENTS.md (Trae)
graphify trae uninstall
graphify trae-cn install           # AGENTS.md (Trae CN)
graphify trae-cn uninstall

# query the graph directly from the terminal (no AI assistant needed)
graphify rebuild-code . --profile core
graphify rebuild-code . --profile training --graphml
graphify query "what connects attention to the optimizer?"
graphify query "show the auth flow" --dfs
graphify query "what is CfgNode?" --budget 500
graphify query "..." --graph path/to/graph.json
```

Works with any mix of file types:

| Type | Extensions | Extraction |
|------|-----------|------------|
| Code | `.py .ts .js .jsx .tsx .go .rs .java .c .cpp .rb .cs .kt .scala .php .swift .lua .zig .ps1 .ex .exs .m .mm .jl` | AST via tree-sitter + call-graph + docstring/comment rationale |
| Docs | `.md .txt .rst` | Concepts + relationships + design rationale via Claude |
| Office | `.docx .xlsx` | Converted to markdown then extracted via Claude (requires `pip install graphifyy[office]`) |
| Papers | `.pdf` | Citation mining + concept extraction |
| Images | `.png .jpg .webp .gif` | Claude vision - screenshots, diagrams, any language |
| Video / Audio | `.mp4 .mov .mkv .webm .avi .m4v .mp3 .wav .m4a .ogg` | Transcribed locally with faster-whisper, transcript fed into Claude extraction (requires `pip install graphifyy[video]`) |
| YouTube / URLs | any video URL | Audio downloaded via yt-dlp, then same Whisper pipeline (requires `pip install graphifyy[video]`) |

### Per-input workload limits

Graphify checks supported input sizes and parser output before adding files to detection results, semantic caches, prompts, or image-provider handoff. A rejected input is skipped as a whole with an actionable warning; batch processing continues with the next input. Invalid limit settings stop the run before inputs are processed. Office conversions and transcripts are published atomically, so a failed conversion or forced transcript refresh leaves the previous complete output in place. These checks do not change graph, report, index, or profile output schemas.

| Work | Default | Override | Enforcement |
|------|---------|----------|-------------|
| General detected input size | 100 MiB per input | `GRAPHIFY_MAX_INPUT_BYTES` | Before file classification that reads content and before counting/parsing |
| Local audio/video input size | 1 GiB per input | `GRAPHIFY_MAX_LOCAL_MEDIA_BYTES` | Before duration probing or transcription |
| URL audio download size | 1 GiB per downloaded file | Existing `GRAPHIFY_MAX_VIDEO_BYTES` | yt-dlp download cap; existing 30-second socket timeout is unchanged |
| PDF pages | 500 per file | `GRAPHIFY_MAX_PDF_PAGES` | Before text extraction |
| DOCX ZIP expansion | 256 MiB per file | `GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES` | ZIP member sizes checked before python-docx opens the file |
| DOCX rendered text | 10 million characters per file | `GRAPHIFY_MAX_DOCX_CHARS` | Before each paragraph or table row is appended |
| XLSX ZIP expansion | 512 MiB per file | `GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES` | ZIP member sizes checked before openpyxl opens the file |
| XLSX worksheets / rows / cells | 100 sheets / 100,000 rows / 1,000,000 cells per file | `GRAPHIFY_MAX_XLSX_SHEETS`, `GRAPHIFY_MAX_XLSX_ROWS`, `GRAPHIFY_MAX_XLSX_CELLS` | While opening worksheet metadata and iterating rows |
| XLSX rendered text | 20 million characters per file | `GRAPHIFY_MAX_XLSX_CHARS` | Before each worksheet, header, or row is appended |
| Image dimensions | 40 million pixels per image | `GRAPHIFY_MAX_IMAGE_PIXELS` | Header inspection before semantic-provider handoff; estimates decode data at 4 bytes per pixel |
| Local media duration | 240 minutes per file | `GRAPHIFY_MAX_MEDIA_DURATION_SECONDS` | PyAV metadata probe before Whisper loads; unknown duration is rejected |
| Processing time | 900 seconds per input | `GRAPHIFY_MAX_PROCESSING_SECONDS` | Cooperative monotonic checks at parser, row/page, download-progress, transcription-segment, and publication boundaries |
| Accounted working data | 512 MiB per input | `GRAPHIFY_MAX_WORKING_BYTES` | Checks tracked expansion, extracted text, image decode estimate, and output data |

The workload-limit overrides in this table must be positive base-10 integers. A malformed or non-positive value aborts the run before parsing or provider handoff. `GRAPHIFY_MAX_VIDEO_BYTES` retains its existing URL-download parsing and behavior. The 900-second and 512-MiB budgets are **per input, not per run**. Timeouts are cooperative: a parser, model initialization, or blocked native call cannot be forcibly interrupted in-process. Accounted working data is a conservative application-level budget, not an operating-system RSS cap. Environments needing a hard memory or wall-clock ceiling should also isolate Graphify in an OS/container resource limit.

## What you get

**God nodes** - highest-degree concepts (what everything connects through)

**Surprising connections** - ranked by composite score. Code-paper edges rank higher than code-code. Each result includes a plain-English why.

**Suggested questions** - 4-5 questions the graph is uniquely positioned to answer

**The "why"** - docstrings, inline comments (`# NOTE:`, `# IMPORTANT:`, `# HACK:`, `# WHY:`), and design rationale from docs are extracted as `rationale_for` nodes. Not just what the code does - why it was written that way.

**Confidence scores** - every INFERRED edge has a `confidence_score` (0.0-1.0). You know not just what was guessed but how confident the model was. EXTRACTED edges are always 1.0.

**Semantic similarity edges** - cross-file conceptual links with no structural connection. Two functions solving the same problem without calling each other, a class in code and a concept in a paper describing the same algorithm.

**Hyperedges** - group relationships connecting 3+ nodes that pairwise edges can't express. All classes implementing a shared protocol, all functions in an auth flow, all concepts from a paper section forming one idea.

**Token benchmark** - printed automatically after every run. On a mixed corpus (Karpathy repos + papers + images): **71.5x** fewer tokens per query vs reading raw files. The first run extracts and builds the graph (this costs tokens). Every subsequent query reads the compact graph instead of raw files — that's where the savings compound. The SHA256 cache means re-runs only re-process changed files.

**Auto-sync** (`--watch`) - run in a background terminal and the graph updates itself as your codebase changes. Code file saves trigger an instant rebuild (AST only, no LLM). Doc/image changes notify you to run `--update` for the LLM re-pass.

Standard rebuilds also keep `graphify-out/index.json` up to date with a `default` graph entry pointing at the current `graph.json` and `GRAPH_REPORT.md`. This keeps graph paths repo-relative rather than machine-specific.

If you use the lower-level watcher directly, `python3 -m graphify.watch PATH --profile core` writes code-only rebuilds into `graphify-out/core/`, generates `graph.html`, and registers `core` in `index.json`.

If you want the same code-only rebuild path without starting a watcher, `graphify rebuild-code PATH --profile core` uses the same pipeline. Add `--graphml` when you also want `graph.graphml` beside the profile-local `graph.json`, `GRAPH_REPORT.md`, and `graph.html`.

The original single-graph flow is still the default and does not require any profile config:

```bash
graphify rebuild-code /path/to/repo
```

That writes the default outputs into:

```text
/path/to/repo/graphify-out/graph.json
/path/to/repo/graphify-out/GRAPH_REPORT.md
/path/to/repo/graphify-out/index.json
```

`.graphifyprofiles.json` is optional and is only used when you want named profiles such as `--profile core` or `--profile platform-backend`.

### Profile Config Reference

Named profiles are defined in `PATH/.graphifyprofiles.json`.

Format:
- top-level `profiles` object
- each key is the profile name
- each profile value is an object with:
  - `kind`: optional string, one of `code`, `docs`, `mixed`, `planning`
  - `purpose`: optional string
  - `includes`: required list of glob-like path patterns
  - `excludes`: required list of glob-like path patterns

Rules enforced by Graphify:
- profile names must be safe output names matching `^[A-Za-z0-9][A-Za-z0-9._-]*$`
- `includes` must be a list of strings
- `excludes` must be a list of strings
- `kind` must be one of `code`, `docs`, `mixed`, `planning` when present
- `purpose` must be a string when present

Patterns are repo-relative. Common examples:
- `docs/**` for a whole subtree
- `README*.md` for root-level files by name pattern
- `**/node_modules/**` for broad recursive exclusion

Example:

```json
{
  "profiles": {
    "core": {
      "kind": "code",
      "purpose": "Main platform/runtime graph",
      "includes": ["config/**", "platform/**", "utils/**", "tests/**"],
      "excludes": ["training/**"]
    },
    "training": {
      "kind": "code",
      "purpose": "Training and fine-tuning workflows",
      "includes": ["training/**"],
      "excludes": []
    }
  }
}
```

Profile filters are applied before extraction, so different profiles produce genuinely different graphs rather than just different output folders.

Named profile rebuilds now support two paths:
- `graphify rebuild-code PATH --profile NAME` for the fast code-only rebuild flow
- `graphify prepare-profile ...` + `graphify finalize-profile ...` for docs, papers, images, and mixed multimodal profiles
- `graphify run code|docs|all PATH` and `graphify update code|docs|all PATH` as higher-level orchestration layers over those same low-level commands

For multimodal grouped runs, Graphify now standardizes the handoff directories under `graphify-out/<profile>/.graphify-state/`:
- `semantic-prompts/` contains one prompt file and one metadata JSON per chunk
- `semantic-results/` is the default place to drop one JSON file per completed chunk
- `graphify finalize-profile` will use that default results directory automatically when `--semantic` is omitted

The multimodal path reuses Graphify's original extraction model: profile filtering happens first, then Graphify runs the same structural and semantic extraction stages on the filtered corpus instead of inventing a separate profile-specific graph model.

**Git hooks** (`graphify hook install`) - installs post-commit and post-checkout hooks. Graph rebuilds automatically after every commit and every branch switch. If a rebuild fails, the hook exits with a non-zero code so git surfaces the error instead of silently continuing. No background process needed.

**Wiki** (`--wiki`) - Wikipedia-style markdown articles per community and god node, with an `index.md` entry point. Point any agent at `index.md` and it can navigate the knowledge base by reading files instead of parsing JSON.

## Worked examples

| Corpus | Files | Reduction | Output |
|--------|-------|-----------|--------|
| Karpathy repos + 5 papers + 4 images | 52 | **71.5x** | [`worked/karpathy-repos/`](worked/karpathy-repos/) |
| graphify source + Transformer paper | 4 | **5.4x** | [`worked/mixed-corpus/`](worked/mixed-corpus/) |
| httpx (synthetic Python library) | 6 | ~1x | [`worked/httpx/`](worked/httpx/) |

Token reduction scales with corpus size. 6 files fits in a context window anyway, so graph value there is structural clarity, not compression. At 52 files (code + papers + images) you get 71x+. Each `worked/` folder has the raw input files and the actual output (`GRAPH_REPORT.md`, `graph.json`) so you can run it yourself and verify the numbers.

## Privacy

graphify sends file contents to your AI coding assistant's underlying model API for semantic extraction of docs, papers, and images — Anthropic (Claude Code), OpenAI (Codex), or whichever provider your platform uses. Code files are processed locally via tree-sitter AST — no file contents leave your machine for code. Video and audio files are transcribed locally with faster-whisper — audio never leaves your machine. No telemetry, usage tracking, or analytics of any kind. The only network calls are to your platform's model API during extraction, using your own API key.

## Tech stack

NetworkX + Leiden (graspologic) + tree-sitter + vis.js. Semantic extraction via Claude (Claude Code), GPT-4 (Codex), or whichever model your platform runs. No Neo4j required, no server, runs entirely locally.

## What we are building next

graphify is the graph layer. We are building [Penpax](https://safishamsi.github.io/penpax.ai) on top of it — an on-device digital twin that connects your meetings, browser history, files, emails, and code into one continuously updating knowledge graph. No cloud, no training on your data. [Join the waitlist.](https://safishamsi.github.io/penpax.ai)

## Star history

[![Star History Chart](https://api.star-history.com/svg?repos=safishamsi/graphify&type=Date)](https://star-history.com/#safishamsi/graphify&Date)

<details>
<summary>Contributing</summary>

**Worked examples** are the most trust-building contribution. Run `/graphify` on a real corpus, save output to `worked/{slug}/`, write an honest `review.md` evaluating what the graph got right and wrong, submit a PR.

**Extraction bugs** - open an issue with the input file, the cache entry (`graphify-out/cache/`), and what was missed or invented.

See [ARCHITECTURE.md](ARCHITECTURE.md) for module responsibilities and how to add a language.

</details>
