# CLAUDE.md

> To the Agent reading this： you will be a experienced senior developer working with me (the user), a junior. Guide and instruct me. Don't assume that I know all the details, but do explain every step you take and walk me through the code.
"JIT learning" is the key, I want to learn as much as we create during the developing: Not only the code but the mindset;
No merely the "how" but the "why". Doing the work, ask A LOT OF QUESTIONS, double-check architecture decisions before actually implementing. Finally, do pair-programming WITH me, instead of work FOR me. Let's finish the project, shall we?”

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A **JSONL + DAG** conversation engine: append-only dialogue storage with multi-parent (merge) nodes, topological path tracing, summary-based time flow (meta-context), CLI interface, and SVG rendering. Written in Traditional Chinese documentation with English code.

The project is a **PKM component** — JSONL files sit within an Obsidian vault as "conversations as thinking." DAG structure captures branching/merging reasoning flows that linear chat history cannot.

## Running

```bash
python main.py
```

Requires Python 3.11+. Dependencies:

```bash
pip install pydantic python-dotenv langchain-google-genai
```

Environment: set `GEMINI_API_KEY` in `.env`.

## Architecture (4 modules, unidirectional dependencies)

```
main.py → multi_par.py          CLI orchestration → DAG data layer
main.py → prompt_builder.py     CLI → prompt assembly
main.py → agent.py              CLI → LLM adapter (Gemini via LangChain)
prompt_builder.py → multi_par.py (read-only: types + graph data)
agent.py has zero local dependencies
```

- **main.py** — CLI entry point. `CliState` dataclass holds session state. Command handlers are `_cmd_*` functions dispatched via a dict. Graph caching uses file mtime+size signature.
- **multi_par.py** — `Graph` and `Node` dataclasses. JSONL parsing (`load()`), append operations, soft delete (tombstone→placeholder), SVG rendering, checkpoint pruning. Core graph algorithms: `flattened_ancestors` (post-order DFS), `paths_to_root` (all-path DFS), `subtree` (BFS).
- **prompt_builder.py** — `ContextStrategy` Protocol with `MainPathStrategy` default. Assembles prompt from: system instructions, conversation history (topological), time flow (chronological summaries), user query. Extensible via `register_strategy()`.
- **agent.py** — Wraps `langchain_google_genai.ChatGoogleGenerativeAI` with `with_structured_output`. Returns `AgentResponse(message, summary)`. Has detailed DNS/network error translation.

## Active Refactoring Direction

See `architecture_design.md` for the complete design spec. See `TODO.md` for the task checklist. Major planned changes:

- `multi_par.py` splits into `dag_engine.py` (core API) + `file_handler.py` (I/O); `main.py` → `cli.py`
- Line-as-ID → UUID (format TBD: UUID4/ULID/NanoID)
- `checkpoint` record type abolished → `session` record (written once at session end)
- New `topology` record type for structural index (written after maintenance ops)
- Single ROOT constraint (no multi-root, no root deletion)
- 3-layer compression: L1 sync sum, L2 async branch compression (local small model via DI), L3 session narrative
- Prompt markup moving from markdown headers to XML tags (`<topology>`, `<conversation>`, `<side_branch>`, `<narrative>`, `<user_query>`)
- Undo/redo (single-layer, in-memory, deferred tombstone)
- Unified `maintain()` pipeline (compact, reorder, rebuild_index)
- Remove logging system; replace with `prompt.md` overwrite for inspection

## Key Design Concepts

- **WYSIWYS (What You See Is What You Save)**: Only store Q-A content visible to the user. No CoT, no tool call raw JSON.
- **Append-only + Maintenance**: Normal ops append only; periodic maintenance (reorder, compact) is allowed.
- **Single ROOT**: Exactly one root node. Enforced at `ask` level; root cannot be deleted.
- **Black-box microservice**: Engine exposes minimal API for LangGraph integration. Compression callbacks injected via Protocol (DI).
- **Soft delete**: `tombstone` record marks deletion; `load()` creates placeholder nodes preserving DAG connectivity.
- **Record types** (current): `meta`, `checkpoint`, `node`, `tombstone`. Target: `meta`, `node`, `tombstone`, `session`, `topology`.

## Data directories (gitignored)

- `jsonls/` — conversation `.jsonl` files
- `logs/` — per-session `.log` files
- `.env` — API key
