from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from agent import AgentError, generate
from multi_par import (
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


JSONL_DIR = Path("jsonls")
LOGS_DIR = Path("logs")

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
    logger: logging.Logger | None = None
    log_path: Path | None = None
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


def _clear_logger(state: CliState) -> None:
    if state.logger is None:
        state.log_path = None
        return

    for handler in list(state.logger.handlers):
        handler.close()
        state.logger.removeHandler(handler)

    state.logger = None
    state.log_path = None


def _setup_file_logger(state: CliState, jsonl_path: Path) -> Path:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"{jsonl_path.stem}.log"
    logger = logging.getLogger(f"jsonl_cli.{jsonl_path.stem}")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(file_handler)

    _clear_logger(state)
    state.logger = logger
    state.log_path = log_path
    logger.info("session_start file=%s", jsonl_path)
    return log_path


def _log_info(state: CliState, message: str) -> None:
    if state.logger is not None:
        state.logger.info(message)


def _log_error(state: CliState, message: str) -> None:
    if state.logger is not None:
        state.logger.error(message)


def _log_prompt(state: CliState, prompt: str, source: str) -> None:
    if state.logger is None:
        return
    state.logger.info("%s PROMPT_BEGIN", source)
    state.logger.info(prompt)
    state.logger.info("%s PROMPT_END", source)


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
    _log_info(state, f"cache_reload file={target.name} lines={len(lines)} nodes={len(graph.nodes)}")
    return graph, lines


def _ensure_graph_cached(state: CliState) -> tuple[Path, Graph, list[str]] | None:
    target = _ensure_open(state)
    if target is None:
        return None

    try:
        signature = _file_signature(target)
    except FileNotFoundError:
        _print_error(f"JSONL file does not exist: {target}", state)
        return None
    except Exception as exc:
        _print_error(str(exc), state)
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
            _print_error(str(exc), state)
            return None

    return target, state.cached_graph, state.cached_lines


def _print_error(message: str, state: CliState | None = None) -> None:
    print(f"[error] {message}")
    if state is not None:
        _log_error(state, message)


def _ensure_open(state: CliState) -> Path | None:
    if state.current_path is None:
        _print_error("No file is open. Use `new <name>` or `open <name>` first.", state)
        return None
    return state.current_path


def _cmd_help(state: CliState, __: list[str]) -> bool:
    _log_info(state, "help")
    print(HELP_TEXT)
    return True


def _cmd_ls(state: CliState, __: list[str]) -> bool:
    JSONL_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(JSONL_DIR.glob("*.jsonl"))
    if not files:
        print("(no .jsonl files in jsonls/)")
        _log_info(state, "ls files=0")
        return True

    for path in files:
        print(path.name)
    _log_info(state, f"ls files={len(files)}")
    return True


def _cmd_new(state: CliState, args: list[str]) -> bool:
    if len(args) != 1:
        _print_error("Usage: new <name>", state)
        return True

    target = _to_jsonl_path(args[0])
    try:
        init_jsonl(target)
    except FileExistsError:
        _print_error(f"File already exists: {target.name}", state)
        return True
    except Exception as exc:
        _print_error(str(exc), state)
        return True

    state.current_path = target
    _invalidate_cache(state)
    log_path = _setup_file_logger(state, target)
    try:
        _reload_cache(state, target)
    except Exception as exc:
        _print_error(str(exc), state)
        return True
    _log_info(state, f"new file={target.name}")
    print(f"Created and opened: {target.name}")
    print(f"logging: {log_path}")
    return True


def _cmd_open(state: CliState, args: list[str]) -> bool:
    if len(args) != 1:
        _print_error("Usage: open <name>", state)
        return True

    target = _to_jsonl_path(args[0])
    state.current_path = target
    _invalidate_cache(state)
    log_path = _setup_file_logger(state, target)
    try:
        _reload_cache(state, target)
    except Exception as exc:
        _print_error(str(exc), state)
        return True
    _log_info(state, f"open file={target.name}")
    print(f"Opened: {target.name}")
    print(f"logging: {log_path}")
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
    _log_info(
        state,
        f"status nodes={len(graph.nodes)} active_node={graph.checkpoint.get('active_node')}",
    )
    return True


def _cmd_show(state: CliState, _: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    _, graph, _ = cached

    active = graph.checkpoint.get("active_node")
    if active is None:
        print("(active node is null)")
        _log_info(state, "show active_node=null")
        return True

    nodes = graph.path_to_root(active)
    if not nodes:
        print("(active path is empty)")
        _log_info(state, "show path=empty")
        return True

    for node in nodes:
        print(f"[{node.line}] Q: {node.q}")
        if node.a:
            print(f"     A: {node.a}")
    _log_info(state, f"show path_len={len(nodes)} active_node={active}")
    return True


def _cmd_paths(state: CliState, _: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    _, graph, _ = cached

    paths = graph.active_paths()
    if not paths:
        print("(no active paths)")
        _log_info(state, "paths count=0")
        return True

    for idx, path_nodes in enumerate(paths, start=1):
        text = " -> ".join(str(node.line) for node in path_nodes)
        print(f"path {idx}: {text}")
    _log_info(state, f"paths count={len(paths)}")
    return True


def _cmd_render(state: CliState, args: list[str]) -> bool:
    target = _ensure_open(state)
    if target is None:
        return True

    if len(args) > 1:
        _print_error("Usage: render [output.svg]", state)
        return True

    output: Path | None = None
    if len(args) == 1:
        output = Path(args[0])
        if output.suffix.lower() != ".svg":
            output = output.with_suffix(".svg")

    try:
        out = render_topology_svg(target, output)
    except Exception as exc:
        _print_error(str(exc), state)
        return True

    print(f"rendered: {out}")
    _log_info(state, f"render output={out}")
    return True


def _cmd_prune_checkpoints(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, _, _ = cached

    if args:
        _print_error("Usage: prune-checkpoints", state)
        return True

    try:
        result = prune_redundant_checkpoints(target)
    except Exception as exc:
        _print_error(str(exc), state)
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"removed_checkpoints: {result['removed']}")
    print(f"kept_checkpoint_line: {result['kept_line']}")
    _log_info(
        state,
        f"prune_checkpoints removed={result['removed']} kept_line={result['kept_line']}",
    )
    return True


def _cmd_delete(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, _, _ = cached

    if len(args) != 1:
        _print_error("Usage: delete <line>", state)
        return True

    try:
        line = int(args[0])
    except ValueError:
        _print_error("line must be an integer", state)
        return True

    try:
        result = delete_node(target, line)
    except Exception as exc:
        _print_error(str(exc), state)
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    if result["already_deleted"]:
        print(f"line {line} is already deleted (placeholder kept).")
        _log_info(state, f"delete line={line} already_deleted=true")
    else:
        print(f"deleted_line: {result['deleted_line']}")
        print(f"placeholder_line: {result['placeholder_line']}")
        _log_info(state, f"delete line={line} placeholder={result['placeholder_line']}")
    return True


def _cmd_switch(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    if len(args) != 1:
        _print_error("Usage: switch <line>", state)
        return True

    try:
        line = int(args[0])
    except ValueError:
        _print_error("line must be an integer", state)
        return True

    if line not in graph.nodes:
        _print_error(f"line {line} does not exist", state)
        return True

    try:
        append_checkpoint(target, line)
    except Exception as exc:
        _print_error(str(exc), state)
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"active_node switched to {line}")
    _log_info(state, f"switch active_node={line}")
    return True


def _cmd_ask(state: CliState, args: list[str]) -> bool:
    cached = _ensure_graph_cached(state)
    if cached is None:
        return True
    target, graph, _ = cached

    if not args:
        _print_error("Usage: ask <text...>", state)
        return True

    query = " ".join(args).strip()
    if not query:
        _print_error("query cannot be empty", state)
        return True

    active = graph.checkpoint.get("active_node")

    try:
        prompt = state.prompt_builder.build(
            query=query,
            graph=graph,
            active_node=active,
            strategy="main_path",
        )
        _log_prompt(state, prompt, "ask")
        response = generate(prompt)
    except AgentError as exc:
        _print_error(str(exc), state)
        return True
    except Exception as exc:
        _print_error(str(exc), state)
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
        _print_error(str(exc), state)
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"[{node.line}] {response.message}")
    print(f"summary: {response.summary}")
    _log_info(
        state,
        f"ask node={node.line} parent={parents} query={query!r} summary={response.summary!r}",
    )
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
        _print_error("Usage: merge <line1,line2,...> <text...>", state)
        return True

    try:
        parent_ids = _parse_parent_ids(args[0])
    except ValueError as exc:
        _print_error(str(exc), state)
        return True

    query = " ".join(args[1:]).strip()
    if not query:
        _print_error("query cannot be empty", state)
        return True

    missing = [line for line in parent_ids if line not in graph.nodes]
    if missing:
        _print_error(f"parent line(s) not found: {missing}", state)
        return True

    try:
        context_nodes = _collect_merge_context(graph, parent_ids)
        prompt = state.prompt_builder.build_from_nodes(query=query, nodes=context_nodes, graph=graph)
        _log_prompt(state, prompt, "merge")
        response = generate(prompt)
    except AgentError as exc:
        _print_error(str(exc), state)
        return True
    except Exception as exc:
        _print_error(str(exc), state)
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
        _print_error(str(exc), state)
        return True
    _invalidate_cache(state)
    if _ensure_graph_cached(state) is None:
        return True

    print(f"[{node.line}] {response.message}")
    print(f"summary: {response.summary}")
    print(f"merged_parents: {parent_ids}")
    _log_info(
        state,
        f"merge node={node.line} parents={parent_ids} query={query!r} summary={response.summary!r}",
    )
    return True


def _cmd_exit(state: CliState, __: list[str]) -> bool:
    _log_info(state, "exit")
    return False


def main() -> None:
    JSONL_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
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
            _print_error(f"Invalid command syntax: {exc}", state)
            continue

        command = parts[0].lower()
        args = parts[1:]

        handler = commands.get(command)
        if handler is None:
            _print_error(f"Unknown command: {command}. Type `help`.", state)
            continue

        _log_info(state, f"command={command} args={args}")
        should_continue = handler(state, args)
        if not should_continue:
            break

    _clear_logger(state)


if __name__ == "__main__":
    main()
