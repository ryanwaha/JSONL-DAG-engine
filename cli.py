from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path

from dag_engine import (
    Graph,
    Node,
    append_node,
    delete_node,
    init_jsonl,
    load,
    maintain,
    render_topology_svg,
    write_session,
)
from prompt_builder import PromptBuilder
from agent import AgentError, generate


JSONL_DIR = Path("jsonls")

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
class CliState:
    current_path: Path | None = None
    prompt_builder: PromptBuilder = field(default_factory=PromptBuilder)
    graph: Graph | None = None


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
    target, graph = result

    print(f"file: {target.name}")
    print(f"nodes: {len(graph.nodes)}")
    print(f"active_node: {graph.active_node[:8] if graph.active_node else None}")
    return True


def _cmd_show(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    _, graph = result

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
    _, graph = result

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
    _, graph = result

    if len(args) != 1:
        _print_error("Usage: switch <id>")
        return True

    target_id = _resolve_node_id(graph, args[0])
    if target_id is None:
        return True

    graph.active_node = target_id
    print(f"active_node switched to {target_id[:8]}")
    return True


def _cmd_ask(state: CliState, args: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    target, graph = result

    if not args:
        _print_error("Usage: ask <text...>")
        return True

    query = " ".join(args).strip()
    if not query:
        _print_error("query cannot be empty")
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
    target, graph = result

    if len(args) < 2:
        _print_error("Usage: merge <id1,id2,...> <text...>")
        return True

    parent_ids = _parse_parent_ids(args[0], graph)
    if parent_ids is None:
        return True

    query = " ".join(args[1:]).strip()
    if not query:
        _print_error("query cannot be empty")
        return True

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

    print(f"[{node.id[:8]}] {response.message}")
    print(f"summary: {response.summary}")
    print(f"merged_parents: {[p[:8] for p in parent_ids]}")
    return True


def _cmd_maintain(state: CliState, _: list[str]) -> bool:
    result = _ensure_graph(state)
    if result is None:
        return True
    target, _ = result

    try:
        maintain(target)
        state.graph = load(target)
    except Exception as exc:
        _print_error(str(exc))
        return True

    print("maintained: compact → reorder → rebuild_index → topology written")
    return True


def _cmd_exit(state: CliState, __: list[str]) -> bool:
    if state.graph is not None and state.current_path is not None:
        try:
            write_session(state.graph, state.current_path)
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