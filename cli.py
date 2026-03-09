from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path

from dag_engine import (
    Graph,
    Node,
    append_checkpoint,
    append_node,
    delete_node,
    init_jsonl,
    load,
    prune_redundant_checkpoints,
    render_topology_svg,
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
  prune-checkpoints          Remove redundant checkpoints (keep last one).
  delete <line>              Soft-delete node and keep a placeholder node.
  switch <line>              Switch active node to line and append checkpoint.
  ask <text...>              Ask model and append node + checkpoint.
  merge <ids> <text...>      Ask model with multiple parent nodes, ids like 8,11.
  exit                       Exit CLI.

Examples:
  new demo
  open demo.jsonl
  ask Explain DAG in one paragraph
  render
  prune-checkpoints
  delete 12
  merge 8,11 Combine these contexts
  switch 12
"""


@dataclass
class CliState:
    current_path: Path | None = None
    prompt_builder: PromptBuilder = field(default_factory=PromptBuilder)
    cached_graph: Graph | None = None
    cached_lines: list[str] | None = None
    file_signature: tuple[int, int] | None = None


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


def _invalidate_cache(state: CliState) -> None:
    state.cached_graph = None
    state.cached_lines = None
    state.file_signature = None


def _file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _reload_cache(state: CliState, target: Path) -> tuple[Graph, list[str]]:
    graph, lines = load(target)
    state.cached_graph = graph
    state.cached_lines = lines
    state.file_signature = _file_signature(target)
    return graph, lines


def _ensure_graph_cached(state: CliState) -> tuple[Path, Graph, list[str]] | None:
    target = _ensure_open(state)
    if target is None:
        return None

    try:
        signature = _file_signature(target)
    except FileNotFoundError:
        _print_error(f"JSONL file does not exist: {target}")
        return None
    except Exception as exc:
        _print_error(str(exc))
        return None

    should_reload = (
        state.cached_graph is None
        or state.cached_lines is None
        or state.file_signature != signature
    )
    if should_reload:
        try:
            _reload_cache(state, target)
        except Exception as exc:
            _print_error(str(exc))
            return None

    return target, state.cached_graph, state.cached_lines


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
    except FileExistsError:
        _print_error(f"File already exists: {target.name}")
        return True
    except Exception as exc:
        _print_error(str(exc))
        return True

    state.current_path = target
    _invalidate_cache(state)
    try:
        _reload_cache(state, target)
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
    state.current_path = target
    _invalidate_cache(state)
    try:
        _reload_cache(state, target)
    except Exception as exc:
        _print_error(str(exc))
        return True
    print(f"Opened: {target.name}")
    return True


def _cmd_status(state: CliState, _: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    print(f"file: {target.name}")
    print(f"nodes: {len(graph.nodes)}")
    print(f"active_node: {graph.checkpoint.get('active_node')}")
    print(f"updated_at: {graph.checkpoint.get('updated_at')}")
    return True


def _cmd_show(state: CliState, _: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    _, graph, _ = cached

    active = graph.checkpoint.get("active_node")
    if active is None:
        print("(active node is null)")
        return True

    nodes = graph.path_to_root(active)
    if not nodes:
        print("(active path is empty)")
        return True

    for node in nodes:
        print(f"[{node.line}] Q: {node.q}")
        if node.a:
            print(f"     A: {node.a}")
    return True


def _cmd_paths(state: CliState, _: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    _, graph, _ = cached

    paths = graph.active_paths()
    if not paths:
        print("(no active paths)")
        return True

    for idx, path_nodes in enumerate(paths, start=1):
        text = " -> ".join(str(node.line) for node in path_nodes)
        print(f"path {idx}: {text}")
    return True


def _cmd_render(state: CliState, args: list[str]) -> bool:
    target = _ensure_open(state)
    if target is None:
        return True

    if len(args) > 1:
        _print_error("Usage: render [output.svg]")
        return True

    output: Path | None = None
    if len(args) == 1:
        output = Path(args[0])
        if output.suffix.lower() != ".svg":
            output = output.with_suffix(".svg")

    try:
        out = render_topology_svg(target, output)
    except Exception as exc:
        _print_error(str(exc))
        return True

    print(f"rendered: {out}")
    return True


def _cmd_prune_checkpoints(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, _, _ = cached

    if args:
        _print_error("Usage: prune-checkpoints")
        return True

    try:
        result = prune_redundant_checkpoints(target)
    except Exception as exc:
        _print_error(str(exc))
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"removed_checkpoints: {result['removed']}")
    print(f"kept_checkpoint_line: {result['kept_line']}")
    return True


def _cmd_delete(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, _, _ = cached

    if len(args) != 1:
        _print_error("Usage: delete <line>")
        return True

    try:
        line = int(args[0])
    except ValueError:
        _print_error("line must be an integer")
        return True

    try:
        result = delete_node(target, line)
    except Exception as exc:
        _print_error(str(exc))
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    if result["already_deleted"]:
        print(f"line {line} is already deleted (placeholder kept).")
    else:
        print(f"deleted_line: {result['deleted_line']}")
        print(f"placeholder_line: {result['placeholder_line']}")
    return True


def _cmd_switch(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    if len(args) != 1:
        _print_error("Usage: switch <line>")
        return True

    try:
        line = int(args[0])
    except ValueError:
        _print_error("line must be an integer")
        return True

    if line not in graph.nodes:
        _print_error(f"line {line} does not exist")
        return True

    try:
        append_checkpoint(target, line)
    except Exception as exc:
        _print_error(str(exc))
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"active_node switched to {line}")
    return True


def _cmd_ask(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    if not args:
        _print_error("Usage: ask <text...>")
        return True

    query = " ".join(args).strip()
    if not query:
        _print_error("query cannot be empty")
        return True

    active = graph.checkpoint.get("active_node")

    try:
        prompt = state.prompt_builder.build(
            query=query,
            graph=graph,
            active_node=active,
            strategy="main_path",
        )
        response = generate(prompt)
    except AgentError as exc:
        _print_error(str(exc))
        return True
    except Exception as exc:
        _print_error(str(exc))
        return True

    parents = [] if active is None else [active]

    try:
        node = append_node(
            target,
            q=query,
            a=response.message,
            sum_text=response.summary,
            parents=parents,
        )
        append_checkpoint(target, node.line)
    except Exception as exc:
        _print_error(str(exc))
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"[{node.line}] {response.message}")
    print(f"summary: {response.summary}")
    return True


def _parse_parent_ids(raw: str) -> list[int]:
    chunks = [part.strip() for part in raw.split(",")]
    if not chunks or any(not part for part in chunks):
        raise ValueError("ids must be comma-separated integers, e.g. 8,11")

    parent_ids: list[int] = []
    for part in chunks:
        try:
            parent_ids.append(int(part))
        except ValueError as exc:
            raise ValueError(f"invalid parent id: {part}") from exc

    deduped = list(dict.fromkeys(parent_ids))
    if len(deduped) < 2:
        raise ValueError("merge requires at least two parent ids")
    return deduped


def _collect_merge_context(graph: Graph, parent_ids: list[int]) -> list[Node]:
    merged: list[Node] = []
    seen: set[int] = set()
    for parent_id in parent_ids:
        nodes = graph.flattened_ancestors(parent_id, include_self=True)
        for node in nodes:
            if node.line not in seen:
                merged.append(node)
                seen.add(node.line)
    return merged


def _cmd_merge(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    if len(args) < 2:
        _print_error("Usage: merge <line1,line2,...> <text...>")
        return True

    try:
        parent_ids = _parse_parent_ids(args[0])
    except ValueError as exc:
        _print_error(str(exc))
        return True

    query = " ".join(args[1:]).strip()
    if not query:
        _print_error("query cannot be empty")
        return True

    missing = [line for line in parent_ids if line not in graph.nodes]
    if missing:
        _print_error(f"parent line(s) not found: {missing}")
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
            target,
            q=query,
            a=response.message,
            sum_text=response.summary,
            parents=parent_ids,
        )
        append_checkpoint(target, node.line)
    except Exception as exc:
        _print_error(str(exc))
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"[{node.line}] {response.message}")
    print(f"summary: {response.summary}")
    print(f"merged_parents: {parent_ids}")
    return True


def _cmd_exit(state: CliState, __: list[str]) -> bool:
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
        "prune-checkpoints": _cmd_prune_checkpoints,
        "prune_cp": _cmd_prune_checkpoints,
        "delete": _cmd_delete,
        "switch": _cmd_switch,
        "ask": _cmd_ask,
        "merge": _cmd_merge,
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