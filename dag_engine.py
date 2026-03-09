from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Optional

import file_handler


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------


@dataclass
class Node:
    line: int
    q: str
    a: Optional[str]
    sum: Optional[str]
    parents: list[int] = field(default_factory=list)

    @property
    def is_root(self) -> bool:
        return len(self.parents) == 0

    def to_record(self) -> dict:
        return {
            "type": "node",
            "parents": self.parents,
            "q": self.q,
            "a": self.a,
            "sum": self.sum,
        }

    def dump(self) -> str:
        return json.dumps(self.to_record(), ensure_ascii=False)


@dataclass
class Graph:
    meta: dict
    checkpoint: dict
    nodes: dict[int, Node] = field(default_factory=dict)
    children: dict[int, list[int]] = field(default_factory=dict)

    def flattened_ancestors(self, line: int, include_self: bool = False) -> list[Node]:
        if line not in self.nodes:
            return []

        visited: set[int] = set()
        visiting: set[int] = set()
        topo_order: list[Node] = []

        def dfs(current: int) -> None:
            if current in visited:
                return
            if current in visiting:
                raise ValueError(f"Cycle detected involving line {current}")

            node = self.nodes.get(current)
            if node is None:
                return

            visiting.add(current)
            for parent in node.parents:
                dfs(parent)
            visiting.remove(current)
            visited.add(current)
            topo_order.append(node)

        target = self.nodes.get(line)
        if target is None:
            return []

        for parent in target.parents:
            dfs(parent)

        if include_self:
            topo_order.append(target)

        return topo_order

    def paths_to_root(self, line: int) -> list[list[Node]]:
        if line not in self.nodes:
            return []

        paths: list[list[Node]] = []

        def dfs(current: int, stack: list[Node], seen: set[int]) -> None:
            if current in seen:
                raise ValueError(f"Cycle detected at line {current}")

            node = self.nodes.get(current)
            if node is None:
                return

            next_stack = stack + [node]
            next_seen = seen | {current}

            if node.is_root:
                paths.append(list(reversed(next_stack)))
                return

            expanded = False
            for parent in node.parents:
                if parent in self.nodes:
                    expanded = True
                    dfs(parent, next_stack, next_seen)

            if not expanded:
                paths.append(list(reversed(next_stack)))

        dfs(line, [], set())
        return paths

    def path_to_root(self, line: int) -> list[Node]:
        paths = self.paths_to_root(line)
        return paths[0] if paths else []

    def active_paths(self) -> list[list[Node]]:
        active_line = self.checkpoint.get("active_node")
        if active_line is None:
            return []
        return self.paths_to_root(active_line)

    def subtree(self, line: int) -> list[Node]:
        result: list[Node] = []
        queue: deque[int] = deque([line])
        visited: set[int] = set()

        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)

            node = self.nodes.get(current)
            if node is None:
                continue

            result.append(node)
            for child in self.children.get(current, []):
                if child not in visited:
                    queue.append(child)

        return result


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _assemble_graph(
    meta: dict,
    checkpoint: dict,
    node_records: dict[int, dict],
    deleted_lines: set[int],
) -> Graph:
    """Build a Graph from raw parsed data returned by file_handler.load_raw()."""
    graph = Graph(meta=meta, checkpoint=checkpoint)

    for lineno in sorted(node_records):
        record = node_records[lineno]
        if lineno in deleted_lines:
            node = Node(
                line=lineno,
                q=f"[deleted node #{lineno}]",
                a=None,
                sum="placeholder for deleted node",
                parents=record["parents"],
            )
        else:
            node = Node(
                line=lineno,
                q=record["q"],
                a=record["a"],
                sum=record["sum"],
                parents=record["parents"],
            )
        graph.nodes[lineno] = node

    for line, node in graph.nodes.items():
        for parent in node.parents:
            graph.children.setdefault(parent, []).append(line)

    return graph


def _node_depths(graph: Graph) -> dict[int, int]:
    depths: dict[int, int] = {}
    visiting: set[int] = set()

    def dfs(line: int) -> int:
        if line in depths:
            return depths[line]
        if line in visiting:
            raise ValueError(f"Cycle detected involving line {line}")

        node = graph.nodes.get(line)
        if node is None:
            return 0

        visiting.add(line)
        parent_depths = [dfs(parent) for parent in node.parents if parent in graph.nodes]
        visiting.remove(line)
        depth = (max(parent_depths) + 1) if parent_depths else 0
        depths[line] = depth
        return depth

    for line in sorted(graph.nodes):
        dfs(line)
    return depths


def _truncate(text: str, max_len: int = 28) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3] + "..."


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load(path: str | Path) -> tuple[Graph, list[str]]:
    meta, checkpoint, node_records, deleted_lines, raw_lines = file_handler.load_raw(path)
    graph = _assemble_graph(meta, checkpoint, node_records, deleted_lines)
    return graph, raw_lines


def append_node(
    path: str | Path,
    q: str,
    a: str | None,
    sum_text: str,
    parents: list[int],
) -> Node:
    if any((not isinstance(p, int)) or isinstance(p, bool) for p in parents):
        raise ValueError("parents must be list[int]")

    target = Path(path)
    graph, lines = load(target)
    line_no = file_handler.next_line_no(lines)
    parent_list = list(dict.fromkeys(parents))

    if line_no in parent_list:
        raise ValueError(f"Line {line_no}: node cannot be its own parent")

    missing = [p for p in parent_list if p not in graph.nodes]
    if missing:
        raise ValueError(f"Parent line(s) not found: {missing}")

    node = Node(line=line_no, q=q, a=a, sum=sum_text, parents=parent_list)
    file_handler.append_raw(target, node.to_record())
    return node


def append_checkpoint(path: str | Path, active_node: int | None) -> dict:
    target = Path(path)
    graph, _ = load(target)

    if active_node is not None:
        if (not isinstance(active_node, int)) or isinstance(active_node, bool):
            raise ValueError("active_node must be int or None")
        if active_node not in graph.nodes:
            raise ValueError(f"active_node {active_node} does not exist")

    checkpoint = {
        "type": "checkpoint",
        "active_node": active_node,
        "updated_at": _utc_now(),
    }
    file_handler.append_raw(target, checkpoint)
    return checkpoint


def delete_node(path: str | Path, target_line: int) -> dict:
    if (not isinstance(target_line, int)) or isinstance(target_line, bool) or target_line <= 0:
        raise ValueError("target_line must be a positive integer")

    target = Path(path)
    graph, lines = load(target)
    if target_line not in graph.nodes:
        raise ValueError(f"line {target_line} does not exist")

    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("type") != "tombstone":
            continue
        if record.get("target_line") == target_line:
            return {
                "deleted_line": target_line,
                "placeholder_line": target_line,
                "already_deleted": True,
            }

    tombstone = {
        "type": "tombstone",
        "target_line": target_line,
        "reason": "node_deleted",
        "placeholder": True,
        "deleted_at": _utc_now(),
    }
    file_handler.append_raw(target, tombstone)
    return {
        "deleted_line": target_line,
        "placeholder_line": target_line,
        "already_deleted": False,
    }


def render_topology_svg(path: str | Path, output_path: str | Path | None = None) -> Path:
    graph, _ = load(path)
    target = Path(path)
    out = Path(output_path) if output_path is not None else target.with_name(f"{target.stem}_graph.svg")

    if not graph.nodes:
        empty_svg = (
            "<svg xmlns='http://www.w3.org/2000/svg' width='520' height='140'>"
            "<rect x='0' y='0' width='520' height='140' fill='#f8fafc'/>"
            "<text x='24' y='76' font-size='18' fill='#334155'>No nodes in graph</text>"
            "</svg>"
        )
        out.write_text(empty_svg, encoding="utf-8")
        return out

    depths = _node_depths(graph)
    groups: dict[int, list[int]] = {}
    for line, depth in depths.items():
        groups.setdefault(depth, []).append(line)
    for lines in groups.values():
        lines.sort()

    max_depth = max(groups)
    max_rows = max(len(lines) for lines in groups.values())

    margin_x = 40
    margin_y = 40
    node_w = 190
    node_h = 56
    x_gap = 260
    y_gap = 95

    width = margin_x * 2 + max_depth * x_gap + node_w
    height = margin_y * 2 + (max_rows - 1) * y_gap + node_h

    positions: dict[int, tuple[int, int]] = {}
    for depth in range(max_depth + 1):
        lines = groups.get(depth, [])
        for row_idx, line in enumerate(lines):
            x = margin_x + depth * x_gap
            y = margin_y + row_idx * y_gap
            positions[line] = (x, y)

    active_node = graph.checkpoint.get("active_node")
    edge_paths: list[str] = []
    for child_line, node in sorted(graph.nodes.items()):
        child_pos = positions.get(child_line)
        if child_pos is None:
            continue
        child_x, child_y = child_pos
        for parent_line in node.parents:
            parent_pos = positions.get(parent_line)
            if parent_pos is None:
                continue
            parent_x, parent_y = parent_pos
            start_x = parent_x + node_w
            start_y = parent_y + node_h // 2
            end_x = child_x
            end_y = child_y + node_h // 2
            mid_x = (start_x + end_x) // 2
            edge_paths.append(
                (
                    f"<path d='M {start_x} {start_y} C {mid_x} {start_y}, {mid_x} {end_y}, {end_x} {end_y}' "
                    "stroke='#64748b' stroke-width='1.6' fill='none' marker-end='url(#arrow)'/>"
                )
            )

    node_boxes: list[str] = []
    for line in sorted(graph.nodes):
        node = graph.nodes[line]
        x, y = positions[line]
        is_active = line == active_node
        fill = "#dbeafe" if is_active else "#f1f5f9"
        stroke = "#1d4ed8" if is_active else "#475569"
        title = escape(node.q)
        label = escape(_truncate(node.q))
        node_boxes.append(
            (
                f"<rect x='{x}' y='{y}' width='{node_w}' height='{node_h}' rx='10' ry='10' "
                f"fill='{fill}' stroke='{stroke}' stroke-width='1.8'/>"
            )
        )
        node_boxes.append(
            f"<text x='{x + 12}' y='{y + 23}' font-size='14' fill='#0f172a'>#{line}</text>"
        )
        node_boxes.append(
            f"<text x='{x + 12}' y='{y + 42}' font-size='12' fill='#334155'>{label}</text>"
        )
        node_boxes.append(f"<title>{title}</title>")

    svg = "\n".join(
        [
            f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}'>",
            "<defs>",
            "<marker id='arrow' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='6' markerHeight='6' orient='auto-start-reverse'>",
            "<path d='M 0 0 L 10 5 L 0 10 z' fill='#64748b'/>",
            "</marker>",
            "</defs>",
            f"<rect x='0' y='0' width='{width}' height='{height}' fill='#ffffff'/>",
            *edge_paths,
            *node_boxes,
            "</svg>",
        ]
    )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg, encoding="utf-8")
    return out


# Re-export from file_handler so callers only need to import dag_engine
from file_handler import (  # noqa: E402
    init_jsonl,
    next_line_no,
    prune_redundant_checkpoints,
)

__all__ = [
    "Node",
    "Graph",
    "load",
    "append_node",
    "append_checkpoint",
    "delete_node",
    "render_topology_svg",
    "init_jsonl",
    "next_line_no",
    "prune_redundant_checkpoints",
]