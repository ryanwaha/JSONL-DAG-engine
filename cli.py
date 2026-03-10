from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from dag_engine import (
    Graph,
    Node,
    CompressionResult,
    append_compression_node,
    append_node,
    delete_node,
    detect_abandoned_branch,
    init_jsonl,
    load,
    maintain,
    render_topology_svg,
    write_session,
    write_tombstone,
)
from prompt_builder import PromptBuilder
from agent import AgentError, CompressionResponse, generate, generate_compression


JSONL_DIR = Path("jsonls")


class StubCompressionCallback:
    """Offline fallback: concatenates L1 sums, no model call."""

    def compress(self, nodes: list[Node]) -> CompressionResult:
        sums = cast(list[str], [n.sum for n in nodes if n.sum and not n.q.startswith("[deleted")])
        return CompressionResult(
            summary=" | ".join(sums) if sums else "(empty branch)",
            keyword=[],
        )


class LlmCompressionCallback:
    """Real implementation: calls Gemini to generate branch summary + keywords."""

    def compress(self, nodes: list[Node]) -> CompressionResult:
        text = "\n".join(
            f"Q: {n.q}\nA: {n.a}"
            for n in nodes
            if not n.q.startswith("[deleted") and n.a
        )
        if not text.strip():
            return CompressionResult(summary="(empty branch)", keyword=[])

        prompt = (
            "Compress this conversation branch into a concise summary and key terms.\n\n"
            + text
        )
        try:
            resp = generate_compression(prompt)
            return CompressionResult(summary=resp.summary, keyword=resp.keyword)
        except Exception:
            # Fallback to L1 sums on any model failure
            sums = cast(list[str], [n.sum for n in nodes if n.sum and not n.q.startswith("[deleted")])
            return CompressionResult(
                summary=" | ".join(sums) if sums else "(compression failed)",
                keyword=[],
            )

HELP_TEXT = """Commands:
  help                       Show this help.
  ls                         List files in jsonls/.
  new <name>                 Create and open a new JSONL file.
  open <name>                Open an existing JSONL file.
  status                     Show current file and active node.
  show                       Show current active main path.
  paths                      Show all paths from active node to roots.
  render [output.svg]        Render DAG topology to an SVG image.
  delete <id>                Soft-delete node and keep a placeholder node.
  switch <id>                Switch active node (id is 8-char ULID prefix).
  ask <text...>              Ask model and append node.
  merge <ids> <text...>      Ask model with multiple parent nodes, ids like abc1,def2.
  undo                       Undo last ask/merge (single-layer, in-memory).
  redo                       Redo last undone ask/merge.
  maintain                   Compact + reorder + rebuild index.
  exit                       Exit CLI and save session.

Examples:
  new demo
  open demo.jsonl
  ask Explain DAG in one paragraph
  render
  delete 01ARZ3ND
  merge 01ARZ3ND,01ARZ3NE Combine these contexts
  switch 01ARZ3ND
"""


@dataclass
class UndoEntry:
    action: str           # "ask" | "merge"
    node: Node            # the created node (preserved for redo restoration)
    prev_active: str | None  # active_node before the action


@dataclass
class CliState:
    current_path: Path | None = None
    prompt_builder: PromptBuilder = field(default_factory=PromptBuilder)
    graph: Graph | None = None
    compression_callback: LlmCompressionCallback = field(default_factory=LlmCompressionCallback)
    undo_entry: UndoEntry | None = None
    redo_entry: UndoEntry | None = None


def _normalize_name(name: str) -> str:
    file_name = Path(name).name
    if not file_name.lower().endswith(".jsonl"):
        file_name += ".jsonl"
    return file_name


def _to_jsonl_path(name: str) -> Path:
    return JSONL_DIR / _normalize_name(name)


def _prompt(state: CliState) -> str:
    if state.current_path is None:
        return "jsonl> "
    return f"jsonl({state.current_path.name})> "


def _ensure_graph(state: CliState) -> tuple[Path, Graph] | None:
    if state.current_path is None:
        _print_error("No file open. Use `new` or `open` first.")
        return None
    if state.graph is None:
        _print_error("Graph not loaded.")
        return None
    return state.current_path, state.graph


def _resolve_node_id(graph: Graph, prefix: str) -> str | None:
    """Resolve a ULID prefix to a full node ID."""
    matches = [nid for nid in graph.nodes if nid.startswith(prefix)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) == 0:
        _print_error(f"No node with prefix {prefix!r}")
    else:
        _print_error(f"Ambiguous prefix {prefix!r} matches {len(matches)} nodes")
    return None


def _print_error(message: str, _state=None) -> None:
    print(f"[error] {message}")


def _ensure_open(state: CliState) -> Path | None:
    if state.current_path is None:
        _print_error("No file is open. Use `new <name>` or `open <name>` first.")
        return None
    return state.current_path


def _cmd_help(state: CliState, __: list[str]) -> bool:
    print(HELP_TEXT)
    return True


def _cmd_ls(state: CliState, __: list[str]) -> bool:
    JSONL_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(JSONL_DIR.glob("*.jsonl"))
    if not files:
        print("(no .jsonl files in jsonls/)")
        return True

    for path in files:
        print(path.name)
    return True


def _cmd_new(state: CliState, args: list[str]) -> bool:
    if len(args) != 1:
        _print_error("Usage: new <name>")
        return True

    target = _to_jsonl_path(args[0])
    try:
        init_jsonl(target)
        state.current_path = target
        state.graph = load(target)
    except FileExistsError:
        _print_error(f"File already exists: {target.name}")
        return True
    except Exception as exc:
        _print_error(str(exc))
        return True

    print(f"Created and opened: {target.name}")
    return True


def _cmd_open(state: CliState, args: list[str]) -> bool:
    if len(args) != 1:
        _print_error("Usage: open <name>")
        return True

    target = _to_jsonl_path(args[0])
    try:
        state.current_path = target
        state.graph = load(target)
    except Exception as exc:
        _print_error(str(exc))
        return True
    print(f"Opened: {target.name}")
    return True


def _cmd_status(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    print(f"file: {target.name}")
    print(f"nodes: {len(graph.nodes)}")
    print(f"active_node: {graph.active_node[:8] if graph.active_node else None}")
    return True


def _cmd_show(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    _, graph = result # type: ignore

    if graph.active_node is None:
        print("(active node is null)")
        return True

    nodes = graph.path_to_root(graph.active_node)
    if not nodes:
        print("(active path is empty)")
        return True

    for node in nodes:
        print(f"[{node.id[:8]}] Q: {node.q}")
        if node.a:
            print(f"      A: {node.a}")
    return True


def _cmd_paths(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    _, graph = result # type: ignore

    paths = graph.active_paths()
    if not paths:
        print("(no active paths)")
        return True

    for idx, path_nodes in enumerate(paths, start=1):
        text = " -> ".join(node.id[:8] for node in path_nodes)
        print(f"path {idx}: {text}")
    return True


def _cmd_render(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    if len(args) > 1:
        _print_error("Usage: render [output.svg]")
        return True

    output: Path | None = None
    if len(args) == 1:
        output = Path(args[0])
        if output.suffix.lower() != ".svg":
            output = output.with_suffix(".svg")

    try:
        out = render_topology_svg(graph, target, output)
    except Exception as exc:
        _print_error(str(exc))
        return True

    print(f"rendered: {out}")
    return True


def _cmd_delete(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    if len(args) != 1:
        _print_error("Usage: delete <id>")
        return True

    target_id = _resolve_node_id(graph, args[0])
    if target_id is None:
        return True

    # Warn before deletion for branch/merge nodes
    node = graph.nodes[target_id]
    child_count = len(graph.children.get(target_id, []))
    if len(node.parents) > 1:
        print(f"[warn] {target_id[:8]} is a merge node ({len(node.parents)} parents). Children will have a broken parent reference.")
    if child_count > 1:
        print(f"[warn] {target_id[:8]} is a branch node ({child_count} children). Subtrees will be orphaned.")
    elif child_count == 1:
        print(f"[warn] {target_id[:8]} has a child node. It will have a broken parent reference.")

    try:
        result = delete_node(graph, target, target_id)
    except Exception as exc:
        _print_error(str(exc))
        return True

    if result["already_deleted"]:
        print(f"{target_id[:8]} is already deleted (placeholder kept).")
    else:
        print(f"deleted: {target_id[:8]}")
    return True


def _cmd_switch(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    if len(args) != 1:
        _print_error("Usage: switch <id>")
        return True

    target_id = _resolve_node_id(graph, args[0])
    if target_id is None:
        return True

    target_node = graph.nodes[target_id]
    if target_node.compressed:
        hint = target_node.parents[0][:8] if target_node.parents else "?"
        _print_error(f"{target_id[:8]} is a compression node. Switch to its parent instead: {hint}")
        return True

    old_active = graph.active_node
    graph.active_node = target_id
    print(f"active_node switched to {target_id[:8]}")

    # Trigger branch compression for abandoned branch (if any)
    if old_active and old_active != target_id:
        branch = detect_abandoned_branch(graph, old_active, target_id)
        if branch:
            compression_result = state.compression_callback.compress(branch)
            leaf_id = branch[-1].id
            scope_ids = [n.id for n in branch]
            cnode = append_compression_node(graph, target, leaf_id, compression_result, scope_ids)
            print(f"compressed branch: {cnode.id[:8]} ({len(branch)} nodes)")

    return True


def _cmd_ask(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    if not args:
        _print_error("Usage: ask <text...>")
        return True

    query = " ".join(args).strip()
    if not query:
        _print_error("query cannot be empty")
        return True

    if graph.active_node and graph.nodes[graph.active_node].compressed:
        _print_error("Cannot ask from a compression node. Switch to a real node first.")
        return True

    try:
        prompt = state.prompt_builder.build(
            query=query,
            graph=graph,
            active_node=graph.active_node,
            strategy="main_path",
        )
        response = generate(prompt)
    except AgentError as exc:
        _print_error(str(exc))
        return True
    except Exception as exc:
        _print_error(str(exc))
        return True

    prev_active = graph.active_node
    parents = [] if graph.active_node is None else [graph.active_node]

    try:
        node = append_node(
            graph,
            target,
            q=query,
            a=response.message,
            sum_text=response.summary,
            parents=parents,
        )
        graph.active_node = node.id
    except Exception as exc:
        _print_error(str(exc))
        return True

    # Flush redo cache (new action invalidates redo history), then record undo
    _flush_redo_cache(state, target)
    state.undo_entry = UndoEntry(action="ask", node=node, prev_active=prev_active)

    print(f"[{node.id[:8]}] {response.message}")
    print(f"summary: {response.summary}")
    return True


def _parse_parent_ids(raw: str, graph: Graph) -> list[str] | None:
    """Parse comma-separated ULID prefixes and resolve them to full IDs."""
    chunks = [part.strip() for part in raw.split(",")]
    if not chunks or any(not part for part in chunks):
        _print_error("ids must be comma-separated prefixes, e.g. 01ARZ,01BBB")
        return None

    parent_ids: list[str] = []
    for part in chunks:
        node_id = _resolve_node_id(graph, part)
        if node_id is None:
            return None
        parent_ids.append(node_id)

    deduped = list(dict.fromkeys(parent_ids))
    if len(deduped) < 2:
        _print_error("merge requires at least two parent ids")
        return None
    return deduped


def _collect_merge_context(graph: Graph, parent_ids: list[str]) -> list[Node]:
    merged: list[Node] = []
    seen: set[str] = set()
    for parent_id in parent_ids:
        nodes = graph.flattened_ancestors(parent_id, include_self=True)
        for node in nodes:
            if node.id not in seen:
                merged.append(node)
                seen.add(node.id)
    return merged


def _cmd_merge(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, graph = result

    if len(args) < 2:
        _print_error("Usage: merge <id1,id2,...> <text...>")
        return True

    parent_ids = _parse_parent_ids(args[0], graph)
    if parent_ids is None:
        return True

    compressed_parents = [pid for pid in parent_ids if graph.nodes[pid].compressed]
    if compressed_parents:
        for pid in compressed_parents:
            hint = graph.nodes[pid].parents[0][:8] if graph.nodes[pid].parents else "?"
            _print_error(f"{pid[:8]} is a compression node. Use its parent instead: {hint}")
        return True

    query = " ".join(args[1:]).strip()
    if not query:
        _print_error("query cannot be empty")
        return True

    # C4: compress abandoned branches BEFORE creating the merge node
    # (after append_node, detect_abandoned_branch diff would be empty)
    current_active = graph.active_node
    for parent_id in parent_ids:
        if parent_id == current_active:
            continue
        branch = detect_abandoned_branch(graph, parent_id, parent_ids[0])
        if branch:
            compression_result = state.compression_callback.compress(branch)
            leaf_id = branch[-1].id
            scope_ids = [n.id for n in branch]
            cnode = append_compression_node(graph, target, leaf_id, compression_result, scope_ids)
            print(f"compressed branch: {cnode.id[:8]} ({len(branch)} nodes)")

    try:
        context_nodes = _collect_merge_context(graph, parent_ids)
        prompt = state.prompt_builder.build_from_nodes(query=query, nodes=context_nodes, graph=graph)
        response = generate(prompt)
    except AgentError as exc:
        _print_error(str(exc))
        return True
    except Exception as exc:
        _print_error(str(exc))
        return True

    prev_active = current_active

    try:
        node = append_node(
            graph,
            target,
            q=query,
            a=response.message,
            sum_text=response.summary,
            parents=parent_ids,
        )
        graph.active_node = node.id
    except Exception as exc:
        _print_error(str(exc))
        return True

    # Flush redo cache, then record undo
    _flush_redo_cache(state, target)
    state.undo_entry = UndoEntry(action="merge", node=node, prev_active=prev_active)

    print(f"[{node.id[:8]}] {response.message}")
    print(f"summary: {response.summary}")
    print(f"merged_parents: {[p[:8] for p in parent_ids]}")
    return True


def _flush_redo_cache(state: CliState, path: Path) -> None:
    """Write tombstone for undone node and clear redo_entry.

    Called when a new action invalidates the redo history, or on exit.
    """
    if state.redo_entry is None:
        return
    write_tombstone(path, state.redo_entry.node.id)
    state.redo_entry = None


def _cmd_undo(state: CliState, _: list[str]) -> bool:
    if state.undo_entry is None:
        print("nothing to undo")
        return True
    entry = state.undo_entry
    state.undo_entry = None
    state.redo_entry = entry

    graph = state.graph
    assert graph is not None

    # Remove node from graph in-memory (no disk write yet)
    node = entry.node
    graph.nodes.pop(node.id, None)
    for parent in node.parents:
        siblings = graph.children.get(parent, [])
        if node.id in siblings:
            siblings.remove(node.id)

    graph.active_node = entry.prev_active
    print(f"undone: {node.id[:8]} (restore with `redo`)")
    return True


def _cmd_redo(state: CliState, _: list[str]) -> bool:
    if state.redo_entry is None:
        print("nothing to redo")
        return True
    entry = state.redo_entry
    state.redo_entry = None
    state.undo_entry = entry

    graph = state.graph
    assert graph is not None

    # Restore node to graph in-memory
    graph._register_node(entry.node)
    graph.active_node = entry.node.id
    print(f"redone: {entry.node.id[:8]}")
    return True


def _cmd_maintain(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    assert result is not None
    target, _ = result # type: ignore

    try:
        maintain(target)
        state.graph = load(target)
    except Exception as exc:
        _print_error(str(exc))
        return True

    print("maintained: compact → reorder → rebuild_index → topology written")
    return True


def _generate_session_narrative(graph: Graph) -> str | None:
    """Generate a 1-2 sentence narrative from nodes created in the current session.

    Falls back to concatenating L1 sums if the model call fails.
    Returns None if there are no session nodes with summaries.
    """
    session_nodes = [
        n for n in graph.nodes.values()
        if n.created_at >= graph.started_at
        and not n.q.startswith("[deleted")
        and not n.compressed
        and n.sum
    ]
    if not session_nodes:
        return None

    sums = cast(list[str], [n.sum for n in session_nodes])
    prompt = (
        "Summarize what happened in this conversation session in 1-2 sentences. "
        "Focus on topics explored and conclusions reached.\n\n"
        + "\n".join(f"- {s}" for s in sums)
    )
    try:
        resp = generate(prompt)
        return resp.summary
    except Exception:
        return " | ".join(sums)  # fallback: join L1 sums


def _cmd_exit(state: CliState, __: list[str]) -> bool:
    if state.graph is not None and state.current_path is not None:
        # Flush redo cache: undone node must be tombstoned before session ends
        _flush_redo_cache(state, state.current_path)
        try:
            narrative = _generate_session_narrative(state.graph)
            write_session(state.graph, state.current_path, narrative=narrative)
        except Exception as exc:
            _print_error(f"Warning: failed to write session: {exc}")
    return False


def main() -> None:
    JSONL_DIR.mkdir(parents=True, exist_ok=True)
    state = CliState()

    commands = {
        "help": _cmd_help,
        "ls": _cmd_ls,
        "new": _cmd_new,
        "open": _cmd_open,
        "status": _cmd_status,
        "show": _cmd_show,
        "paths": _cmd_paths,
        "render": _cmd_render,
        "delete": _cmd_delete,
        "switch": _cmd_switch,
        "ask": _cmd_ask,
        "merge": _cmd_merge,
        "undo": _cmd_undo,
        "redo": _cmd_redo,
        "maintain": _cmd_maintain,
        "exit": _cmd_exit,
        "quit": _cmd_exit,
    }

    print("JSONL DAG CLI. Type `help` for commands.")

    while True:
        try:
            raw = input(_prompt(state)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not raw:
            continue

        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            _print_error(f"Invalid command syntax: {exc}")
            continue

        command = parts[0].lower()
        args = parts[1:]

        handler = commands.get(command)
        if handler is None:
            _print_error(f"Unknown command: {command}. Type `help`.")
            continue

        should_continue = handler(state, args)
        if not should_continue:
            break


if __name__ == "__main__":
    main()