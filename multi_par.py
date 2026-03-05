from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Optional


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _parse_json_line(raw: str, lineno: int) -> dict:
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Line {lineno}: invalid JSON ({exc.msg})") from exc

    if not isinstance(record, dict):
        raise ValueError(f"Line {lineno}: JSON value must be an object")
    return record


def _parse_parents(record: dict, lineno: int) -> list[int]:
    raw_parents = record.get("parents")

    if raw_parents is None:
        legacy_parent = record.get("parent")
        parents = [] if legacy_parent is None else [legacy_parent]
    else:
        if not isinstance(raw_parents, list):
            raise ValueError(f"Line {lineno}: parents must be a list")
        parents = raw_parents

    if any((not isinstance(p, int)) or isinstance(p, bool) for p in parents):
        raise ValueError(f"Line {lineno}: parents must be list[int]")

    parents = list(dict.fromkeys(parents))

    if lineno in parents:
        raise ValueError(f"Line {lineno}: node cannot be its own parent")

    return parents


def _validate_checkpoint(record: dict, lineno: int) -> dict:
    active_node = record.get("active_node")
    if active_node is not None and ((not isinstance(active_node, int)) or isinstance(active_node, bool)):
        raise ValueError(f"Line {lineno}: checkpoint.active_node must be int or null")
    return record


def _parse_tombstone_target(record: dict, lineno: int) -> int | None:
    target = record.get("target_line")
    if target is None:
        return None
    if (not isinstance(target, int)) or isinstance(target, bool):
        raise ValueError(f"Line {lineno}: tombstone.target_line must be int")
    if target <= 0:
        raise ValueError(f"Line {lineno}: tombstone.target_line must be positive")
    return target


def _append_json_line(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def next_line_no(raw_lines: list[str]) -> int:
    return len(raw_lines) + 1


def init_jsonl(path: str | Path, graph_id: str | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"File already exists: {target}")

    gid = graph_id or target.stem
    meta = {
        "type": "meta",
        "graph_id": gid,
        "created_at": _utc_now(),
        "schema_version": 1,
    }
    checkpoint = {
        "type": "checkpoint",
        "active_node": None,
        "updated_at": _utc_now(),
    }
    target.write_text(
        json.dumps(meta, ensure_ascii=False) + "\n" + json.dumps(checkpoint, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def load(path: str | Path) -> tuple[Graph, list[str]]:
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JSONL file does not exist: {target}")

    lines = target.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("JSONL must contain at least a meta record")

    meta: dict | None = None
    checkpoint: dict | None = None
    node_records: dict[int, dict] = {}
    deleted_lines: set[int] = set()
    graph = Graph(meta={}, checkpoint={})

    for lineno, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue

        record = _parse_json_line(stripped, lineno)
        record_type = record.get("type")

        if record_type == "meta":
            if meta is None:
                meta = record
            continue

        if record_type == "checkpoint":
            checkpoint = _validate_checkpoint(record, lineno)
            continue

        if record_type == "tombstone":
            target_line = _parse_tombstone_target(record, lineno)
            if target_line is not None:
                deleted_lines.add(target_line)
            continue

        if record_type != "node":
            continue

        if "q" not in record:
            raise ValueError(f"Line {lineno}: node.q is required")

        node_records[lineno] = {
            "q": record["q"],
            "a": record.get("a"),
            "sum": record.get("sum"),
            "parents": _parse_parents(record, lineno),
        }

    if meta is None:
        raise ValueError("JSONL missing meta record")

    if checkpoint is None:
        checkpoint = {
            "type": "checkpoint",
            "active_node": None,
            "updated_at": _utc_now(),
        }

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

    graph.meta = meta
    graph.checkpoint = checkpoint
    return graph, lines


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
    line_no = next_line_no(lines)
    parent_list = list(dict.fromkeys(parents))

    if line_no in parent_list:
        raise ValueError(f"Line {line_no}: node cannot be its own parent")

    missing = [p for p in parent_list if p not in graph.nodes]
    if missing:
        raise ValueError(f"Parent line(s) not found: {missing}")

    node = Node(line=line_no, q=q, a=a, sum=sum_text, parents=parent_list)
    _append_json_line(target, node.to_record())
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
    _append_json_line(target, checkpoint)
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
        record = _parse_json_line(stripped, idx)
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
    _append_json_line(target, tombstone)
    return {
        "deleted_line": target_line,
        "placeholder_line": target_line,
        "already_deleted": False,
    }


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


def prune_redundant_checkpoints(path: str | Path) -> dict:
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JSONL file does not exist: {target}")

    lines = target.read_text(encoding="utf-8").splitlines()
    checkpoint_indexes: list[int] = []

    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            continue
        record = _parse_json_line(stripped, idx + 1)
        if record.get("type") == "checkpoint":
            checkpoint_indexes.append(idx)

    if len(checkpoint_indexes) <= 1:
        return {
            "removed": 0,
            "kept_line": (checkpoint_indexes[0] + 1) if checkpoint_indexes else None,
        }

    keep_idx = checkpoint_indexes[-1]
    removed = 0

    for idx in checkpoint_indexes[:-1]:
        tombstone = {
            "type": "tombstone",
            "reason": "ckpt",
        }
        lines[idx] = json.dumps(tombstone, ensure_ascii=False)
        removed += 1

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "removed": removed,
        "kept_line": keep_idx + 1,
    }
