# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Pair-programming persona**: Act as an experienced senior developer working with a junior. Explain every step — not just *how* but *why*. Ask questions before implementing, double-check architecture decisions, and teach through doing. JIT learning is the goal.

## Project Overview

A **JSONL + DAG** conversation engine: append-only dialogue storage with multi-parent (merge) nodes, topological path tracing, summary-based time flow (meta-context), CLI interface, and SVG rendering. Documentation is in Traditional Chinese; code is in English.

This is a **PKM component** — JSONL files live inside an Obsidian vault as "conversations as thinking." The DAG captures branching/merging reasoning flows that linear chat history cannot represent.

## Running

```bash
python main.py
```

Requires Python 3.11+. Install dependencies:

```bash
pip install pydantic python-dotenv langchain-google-genai
```

Set `GEMINI_API_KEY` in `.env`. The LLM used is `gemini-2.5-flash-lite` (configured in `agent.py`).

## Architecture — Current State (POC)

4 modules, strictly unidirectional imports:

```
main.py → multi_par.py          CLI orchestration → DAG + I/O layer
main.py → prompt_builder.py     CLI → prompt assembly
main.py → agent.py              CLI → LLM adapter
prompt_builder.py → multi_par.py  (read-only: types + graph data)
agent.py  — zero local dependencies
```

- **`main.py`** — CLI REPL. `CliState` holds session state. Commands dispatched via a `dict` of `_cmd_*` handlers. Graph is cached by `(mtime_ns, file_size)` signature and invalidated after every mutation. Aliases: `quit` = `exit`, `prune_cp` = `prune-checkpoints`.
- **`multi_par.py`** — `Graph` and `Node` dataclasses. `load()` parses the full JSONL on every call (called by every mutating function for parent validation). Core algorithms: `flattened_ancestors` (post-order DFS), `paths_to_root` (all-path DFS), `subtree` (BFS). `prune_redundant_checkpoints` is the **only function that does an in-place file rewrite** — a deliberate exception to append-only, targeting removal of the `checkpoint` record type in the refactor.
- **`prompt_builder.py`** — `ContextStrategy` Protocol with `MainPathStrategy` default (active node → root). Builds prompt with markdown headers: system instructions, conversation history, time flow (chronological `sum` fields), user query. Extensible via `register_strategy()`.
- **`agent.py`** — Wraps `ChatGoogleGenerativeAI` with `with_structured_output`. Returns `AgentResponse(message, summary)`. Uses a module-level lazy singleton (`_structured_model`). Includes DNS/network error translation for Windows.

### Current JSONL record types

| type | role |
|---|---|
| `meta` | graph identity, written once on `init` |
| `checkpoint` | active node pointer, appended after every `ask`/`switch` |
| `node` | Q-A pair with parents list and `sum` |
| `tombstone` | soft-delete marker; `load()` turns target into a placeholder node |

Node IDs are currently **line numbers** (1-based). This is the key fragility driving the refactor.

## Architecture — Target State (Refactor)

Full spec: `architecture_design.md`. Task checklist: `TODO.md`. Design philosophy: `core_philosophy.md`.

Key changes:
- `multi_par.py` → `dag_engine.py` (core API) + `file_handler.py` (I/O)
- `main.py` → `cli.py`
- Line-as-ID → UUID (UUID4/ULID/NanoID, TBD)
- `checkpoint` abolished → `session` record (written once at session end, in-memory otherwise)
- New `topology` record type (structural index, written after maintenance ops)
- Single ROOT constraint enforced at `ask` level; root deletion forbidden
- 3-layer compression: L1 sync `sum`, L2 async branch compression node (DI via `CompressionCallback` Protocol), L3 `session.narrative`
- Prompt markup: markdown headers → XML tags (`<topology>`, `<conversation>`, `<side_branch>`, `<narrative>`, `<user_query>`)
- Undo/redo: single-layer, in-memory, deferred tombstone write
- Unified `maintain()` pipeline: `compact` → `reorder` → `rebuild_index` → write `topology`
- Logging system removed; replaced by `prompt.md` overwrite for inspection

## Key Design Invariants

- **WYSIWYS**: Only store Q-A content the user sees. No CoT, no raw tool JSON.
- **Append-only**: Normal ops only append. Maintenance (reorder, compact) may rewrite, but is a separate, explicit pipeline.
- **Single ROOT**: Exactly one parentless node per graph. Root cannot be deleted.
- **Black-box API**: `dag_engine.py` is a microservice. Compression injected via Protocol (DI), not hardcoded.
- **Soft delete**: tombstone → placeholder preserves DAG connectivity across deletions.

## Data directories (gitignored)

- `jsonls/` — conversation `.jsonl` files
- `logs/` — per-session `.log` files
- `legacy/` — early POC scripts, kept for reference only
