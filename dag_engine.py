from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Optional, Protocol

import file_handler
from file_handler import init_jsonl, generate_id  # re-exported in __all__


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Compression types (DI interface)
# ---------------------------------------------------------------------------


@dataclass
class CompressionResult:
    summary: str
    keyword: list[str]


class CompressionCallback(Protocol):
    def compress(self, nodes: list) -> CompressionResult:
        ...


# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------


@dataclass
class Node:
    id: str
    q: str
    a: Optional[str]
    sum: Optional[str]
    parents: list[str] = field(default_factory=list)
    created_at: str = ""
    compressed: bool = False
    keyword: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    log_ref: int | None = None

    @property
    def is_root(self) -> bool:
        return len(self.parents) == 0

    def to_record(self) -> dict:
        record: dict = {
            "type": "node",
            "id": self.id,
            "parents": self.parents,
            "q": self.q,
            "a": self.a,
            "sum": self.sum,
            "created_at": self.created_at,
        }
        if self.compressed:
            record["compressed"] = True
            record["keyword"] = self.keyword
            record["scope"] = self.scope
        if self.log_ref is not None:
            record["log_ref"] = self.log_ref
        return record

    def dump(self) -> str:
        return json.dumps(self.to_record(), ensure_ascii=False)


@dataclass
class Graph:
    meta: dict
    active_node: Optional[str]
    nodes: dict[str, Node] = field(default_factory=dict)
    children: dict[str, list[str]] = field(default_factory=dict)
    session_id: str = field(default_factory=file_handler.generate_id)
    started_at: str = field(default_factory=_utc_now)
    session_records: list[dict] = field(default_factory=list)

    def _register_node(self, node: Node) -> None:
        """Add node to graph and update children index. Pure memory op."""
        self.nodes[node.id] = node
        for parent in node.parents:
            self.children.setdefault(parent, []).append(node.id)

    def _mark_deleted(self, node_id: str) -> None:
        """Replace node with placeholder in-memory. Pure memory op."""
        node = self.nodes[node_id]
        node.q = f"[deleted {node_id[:8]}]"
        node.a = None
        node.sum = "placeholder for deleted node"

    def flattened_ancestors(self, node_id: str, include_self: bool = False) -> list[Node]:
        if node_id not in self.nodes:
            return []

        visited: set[str] = set()
        visiting: set[str] = set()
        topo_order: list[Node] = []

        def dfs(current: str) -> None:
            if current in visited:
                return
            if current in visiting:
                raise ValueError(f"Cycle detected involving {current}")

            node = self.nodes.get(current)
            if node is None:
                return

            visiting.add(current)
            for parent in node.parents:
                dfs(parent)
            visiting.remove(current)
            visited.add(current)
            topo_order.append(node)

        target = self.nodes.get(node_id)
        if target is None:
            return []

        for parent in target.parents:
            dfs(parent)

        if include_self:
            topo_order.append(target)

        return topo_order

    def paths_to_root(self, node_id: str) -> list[list[Node]]:
        if node_id not in self.nodes:
            return []

        paths: list[list[Node]] = []

        def dfs(current: str, stack: list[Node], seen: set[str]) -> None:
            if current in seen:
                raise ValueError(f"Cycle detected at {current}")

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

        dfs(node_id, [], set())
        return paths

    def path_to_root(self, node_id: str) -> list[Node]:
        paths = self.paths_to_root(node_id)
        return paths[0] if paths else []

    def active_paths(self) -> list[list[Node]]:
        if self.active_node is None:
            return []
        return self.paths_to_root(self.active_node)

    def subtree(self, node_id: str) -> list[Node]:
        result: list[Node] = []
        queue: deque[str] = deque([node_id])
        visited: set[str] = set()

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


def _assemble_graph(result: file_handler.LoadResult) -> Graph:
    """Build a Graph from a LoadResult returned by file_handler.load_raw()."""
    graph = Graph(
        meta=result.meta,
        active_node=result.active_node,
        session_records=result.session_records,
    )

    for node_id in sorted(result.node_records):
        record = result.node_records[node_id]
        if node_id in result.deleted_ids:
            node = Node(
                id=node_id,
                q=f"[deleted {node_id[:8]}]",
                a=None,
                sum="placeholder for deleted node",
                parents=record["parents"],
                created_at=record.get("created_at", ""),
            )
        else:
            node = Node(
                id=node_id,
                q=record["q"],
                a=record["a"],
                sum=record["sum"],
                parents=record["parents"],
                created_at=record.get("created_at", ""),
                compressed=record.get("compressed", False),
                keyword=record.get("keyword", []),
                scope=record.get("scope", []),
                log_ref=record.get("log_ref"),
            )
        graph.nodes[node_id] = node

    for node_id, node in graph.nodes.items():
        for parent in node.parents:
            graph.children.setdefault(parent, []).append(node_id)

    return graph


def _node_depths(graph: Graph) -> dict[str, int]:
    depths: dict[str, int] = {}
    visiting: set[str] = set()

    def dfs(node_id: str) -> int:
        if node_id in depths:
            return depths[node_id]
        if node_id in visiting:
            raise ValueError(f"Cycle detected involving {node_id}")

        node = graph.nodes.get(node_id)
        if node is None:
            return 0

        visiting.add(node_id)
        parent_depths = [dfs(parent) for parent in node.parents if parent in graph.nodes]
        visiting.remove(node_id)
        depth = (max(parent_depths) + 1) if parent_depths else 0
        depths[node_id] = depth
        return depth

    for node_id in sorted(graph.nodes):
        dfs(node_id)
    return depths


def _truncate(text: str, max_len: int = 28) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3] + "..."


# ---------------------------------------------------------------------------
# Maintenance helpers (used by maintain())
# ---------------------------------------------------------------------------


def _compact(lines: list[str], graph: Graph) -> tuple[list[str], Graph]:
    """Remove tombstoned leaf nodes (no children) from lines and graph."""
    leaf_tombstoned: set[str] = {
        nid
        for nid, node in graph.nodes.items()
        if node.q.startswith("[deleted") and not graph.children.get(nid)
    }
    if not leaf_tombstoned:
        return lines, graph

    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            new_lines.append(stripped)
            continue
        rtype = record.get("type")
        if rtype == "node" and record.get("id") in leaf_tombstoned:
            continue
        if rtype == "tombstone" and record.get("target_id") in leaf_tombstoned:
            continue
        new_lines.append(stripped)

    for nid in leaf_tombstoned:
        node = graph.nodes.pop(nid)
        for parent in node.parents:
            siblings = graph.children.get(parent, [])
            siblings = [c for c in siblings if c != nid]
            if siblings:
                graph.children[parent] = siblings
            else:
                graph.children.pop(parent, None)
        graph.children.pop(nid, None)

    return new_lines, graph


def _reorder(lines: list[str], graph: Graph) -> list[str]:
    """Topologically sort node lines; keep meta first, sessions last."""
    meta_lines: list[str] = []
    node_lines: dict[str, str] = {}
    tombstone_lines: list[str] = []
    session_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        rtype = record.get("type")
        if rtype == "meta":
            meta_lines.append(stripped)
        elif rtype == "node":
            nid = record.get("id")
            if nid:
                node_lines[nid] = stripped
        elif rtype == "tombstone":
            tombstone_lines.append(stripped)
        elif rtype == "session":
            session_lines.append(stripped)
        # topology lines are discarded — maintain() appends a fresh one

    depths = _node_depths(graph)
    sorted_ids = sorted(node_lines, key=lambda nid: (depths.get(nid, 0), nid))
    sorted_node_lines = [node_lines[nid] for nid in sorted_ids]

    return meta_lines + sorted_node_lines + tombstone_lines + session_lines


def _build_line_index(lines: list[str]) -> dict[str, int]:
    """Return {node_id: 1-based line number} for the given line list."""
    index: dict[str, int] = {}
    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if record.get("type") == "node":
            nid = record.get("id")
            if nid:
                index[nid] = lineno
    return index


def _build_topology_record(graph: Graph, line_index: dict[str, int]) -> dict:
    edges = [
        [parent, nid]
        for nid, node in sorted(graph.nodes.items())
        for parent in node.parents
    ]
    roots = [nid for nid, node in graph.nodes.items() if node.is_root]
    return {
        "type": "topology",
        "edges": edges,
        "line_index": line_index,
        "roots": roots,
        "updated_at": _utc_now(),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load(path: str | Path) -> Graph:
    return _assemble_graph(file_handler.load_raw(path))


def append_node(
    graph: Graph,
    path: Path,
    q: str,
    a: str | None,
    sum_text: str,
    parents: list[str],
    node_id: str | None = None,
    log_ref: int | None = None,
) -> Node:
    # Validate parents
    missing = [p for p in parents if p not in graph.nodes]
    if missing:
        raise ValueError(f"Parent ID(s) not found: {missing}")

    # Single ROOT constraint: only one parentless node allowed
    if not parents:
        existing_roots = [n for n in graph.nodes.values() if n.is_root]
        if existing_roots:
            raise ValueError(
                f"Graph already has a root node ({existing_roots[0].id[:8]}). "
                "A graph can only have one root."
            )

    # Generate ULID + create Node
    node = Node(
        id=node_id or file_handler.generate_id(),
        q=q, a=a, sum=sum_text, parents=parents,
        created_at=_utc_now(),
        log_ref=log_ref,
    )

    # Mutate memory (delegates to Graph method)
    graph._register_node(node)

    # Append to file
    file_handler.append_raw(path, node.to_record())
    return node


def write_session(graph: Graph, path: Path, narrative: str | None = None) -> None:
    """Append session record on exit (active_node persistence + optional narrative)."""
    if graph.active_node is None:
        return
    record: dict = {
        "type": "session",
        "session_id": graph.session_id,
        "active_node": graph.active_node,
        "started_at": graph.started_at,
        "ended_at": _utc_now(),
    }
    if narrative:
        record["narrative"] = narrative
    file_handler.append_raw(path, record)


def detect_abandoned_branch(graph: Graph, old_active: str, new_active: str) -> list[Node]:
    """Return nodes on the old branch not shared with the new active path.

    Returns empty list when:
    - old == new (no movement)
    - new is an ancestor of old (same-path backtracking, C1 guard)
    - No divergent nodes exist
    """
    if old_active == new_active:
        return []

    old_ancestor_ids = {n.id for n in graph.flattened_ancestors(old_active, include_self=True)}

    # C1: new is an ancestor of old → same-path backtracking, do not compress
    if new_active in old_ancestor_ids:
        return []

    new_ancestor_ids = {n.id for n in graph.flattened_ancestors(new_active, include_self=True)}
    old_path = graph.flattened_ancestors(old_active, include_self=True)

    return [
        n for n in old_path
        if n.id not in new_ancestor_ids
        and not n.compressed
        and not n.q.startswith("[deleted")
    ]


def append_compression_node(
    graph: Graph,
    path: Path,
    branch_leaf_id: str,
    result: CompressionResult,
    scope_ids: list[str],
) -> Node:
    """Create a compression node pinned as child of the branch leaf and persist it."""
    node = Node(
        id=file_handler.generate_id(),
        q="[compressed branch summary]",
        a=None,
        sum=result.summary,
        parents=[branch_leaf_id],
        created_at=_utc_now(),
        compressed=True,
        keyword=result.keyword,
        scope=scope_ids,
    )
    graph._register_node(node)
    file_handler.append_raw(path, node.to_record())
    return node


def delete_node(graph: Graph, path: Path, target_id: str) -> dict:
    if target_id not in graph.nodes:
        raise ValueError(f"Node {target_id} not found")

    node = graph.nodes[target_id]

    # Check if already deleted
    if node.q.startswith("[deleted"):
        return {"target_id": target_id, "already_deleted": True, "is_root": False, "is_branch": False, "is_merge": False}

    # Single ROOT constraint: root cannot be deleted
    if node.is_root:
        raise ValueError(
            f"Cannot delete root node ({target_id[:8]}). Root is required for DAG integrity."
        )

    is_branch = len(graph.children.get(target_id, [])) > 1
    is_merge = len(node.parents) > 1

    # Mutate memory (delegates to Graph method)
    graph._mark_deleted(target_id)

    # Append tombstone to file
    tombstone = {
        "type": "tombstone",
        "target_id": target_id,
        "reason": "node_deleted",
        "deleted_at": _utc_now(),
    }
    file_handler.append_raw(path, tombstone)
    return {"target_id": target_id, "already_deleted": False, "is_branch": is_branch, "is_merge": is_merge}


def write_tombstone(path: Path, node_id: str) -> None:
    """Write a tombstone record to disk without modifying in-memory graph.

    Used to flush deferred deletes (e.g. undo/redo cache eviction).
    """
    record = {
        "type": "tombstone",
        "target_id": node_id,
        "reason": "node_deleted",
        "deleted_at": _utc_now(),
    }
    file_handler.append_raw(path, record)


def switch_active(
    graph: Graph,
    path: Path,
    target_id: str,
    compression_callback: CompressionCallback | None = None,
) -> Node | None:
    """Move active_node to target_id and optionally compress the abandoned branch.

    Returns the compression Node if one was created, else None.
    Raises ValueError if target_id is not in the graph or is a compression node.
    """
    if target_id not in graph.nodes:
        raise ValueError(f"Node {target_id} not found")

    target_node = graph.nodes[target_id]
    if target_node.compressed:
        hint = target_node.parents[0][:8] if target_node.parents else "?"
        raise ValueError(
            f"{target_id[:8]} is a compression node. Switch to its parent instead: {hint}"
        )

    old_active = graph.active_node
    graph.active_node = target_id

    if compression_callback is None or old_active is None or old_active == target_id:
        return None

    branch = detect_abandoned_branch(graph, old_active, target_id)
    if not branch:
        return None

    result = compression_callback.compress(branch)
    leaf_id = branch[-1].id
    scope_ids = [n.id for n in branch]
    return append_compression_node(graph, path, leaf_id, result, scope_ids)


def maintain(path: Path, operations: list[str] | None = None) -> None:
    """Apply maintenance operations and write a fresh topology record.

    Default pipeline: compact → reorder → rebuild_index.
    The file is fully rewritten at the end (not append-only).
    """
    ops = operations or ["compact", "reorder", "rebuild_index"]
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    graph = _assemble_graph(file_handler.load_raw(path))

    line_index: dict[str, int] = {}
    for op in ops:
        if op == "compact":
            lines, graph = _compact(lines, graph)
        elif op == "reorder":
            lines = _reorder(lines, graph)
        elif op == "rebuild_index":
            line_index = _build_line_index(lines)

    topology = _build_topology_record(graph, line_index)
    lines.append(json.dumps(topology, ensure_ascii=False))
    file_handler.rewrite(path, lines)


def render_topology_svg(graph: Graph, path: Path, output_path: str | Path | None = None) -> Path:
    out = Path(output_path) if output_path is not None else path.with_name(f"{path.stem}_graph.svg")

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
    groups: dict[int, list[str]] = {}
    for node_id, depth in depths.items():
        groups.setdefault(depth, []).append(node_id)
    for node_ids in groups.values():
        node_ids.sort()

    max_depth = max(groups)
    max_rows = max(len(node_ids) for node_ids in groups.values())

    margin_x = 40
    margin_y = 40
    node_w = 190
    node_h = 56
    x_gap = 260
    y_gap = 95

    width = margin_x * 2 + max_depth * x_gap + node_w
    height = margin_y * 2 + (max_rows - 1) * y_gap + node_h

    positions: dict[str, tuple[int, int]] = {}
    for depth in range(max_depth + 1):
        node_ids = groups.get(depth, [])
        for row_idx, node_id in enumerate(node_ids):
            x = margin_x + depth * x_gap
            y = margin_y + row_idx * y_gap
            positions[node_id] = (x, y)

    edge_paths: list[str] = []
    for child_id, node in sorted(graph.nodes.items()):
        child_pos = positions.get(child_id)
        if child_pos is None:
            continue
        child_x, child_y = child_pos
        for parent_id in node.parents:
            parent_pos = positions.get(parent_id)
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
    for node_id in sorted(graph.nodes):
        node = graph.nodes[node_id]
        x, y = positions[node_id]
        is_active = node_id == graph.active_node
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
            f"<text x='{x + 12}' y='{y + 23}' font-size='14' fill='#0f172a'>{node_id[:8]}</text>"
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


__all__ = [
    "Node",
    "Graph",
    "CompressionResult",
    "CompressionCallback",
    "load",
    "append_node",
    "append_compression_node",
    "detect_abandoned_branch",
    "delete_node",
    "write_session",
    "write_tombstone",
    "switch_active",
    "maintain",
    "render_topology_svg",
    "init_jsonl",
    "generate_id",
]