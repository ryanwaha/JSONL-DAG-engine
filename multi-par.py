"""
JSONL DAG - Minimal POC
Line number as uid, tombstone for deletion.

File structure:
  Line 1  meta
  Line 2  checkpoint
  Line 3+ node | tombstone
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Node:
    line: int                        # physical line number = uid
    q: str
    a: Optional[str]
    status: str                      # pending | complete | failed
    parents: list[int] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    semantic_refs: list[str] = field(default_factory=list)

    @property
    def is_root(self) -> bool:
        return len(self.parents) == 0


@dataclass
class Graph:
    meta: dict
    checkpoint: dict
    nodes: dict[int, Node] = field(default_factory=dict)   # line -> Node
    children: dict[int, list[int]] = field(default_factory=dict)  # line -> [child lines]

    # ------------------------------------------------------------------
    # Traversal
    # ------------------------------------------------------------------
    def paths_to_root(self, line: int) -> list[list[Node]]:
        """Return every root-first path from target node to all reachable roots."""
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

            # If parents are missing (e.g. tombstoned), treat this as boundary/root.
            if not expanded:
                paths.append(list(reversed(next_stack)))

        dfs(line, [], set())
        return paths

    def path_to_root(self, line: int) -> list[Node]:
        """Backward-compatible single-path helper (returns the first path)."""
        paths = self.paths_to_root(line)
        return paths[0] if paths else []

    def active_paths(self) -> list[list[Node]]:
        """Return every root-first path for checkpoint.active_node."""
        active_line = self.checkpoint.get("active_node")
        if active_line is None:
            return []
        return self.paths_to_root(active_line)

    def active_path(self) -> list[Node]:
        """Backward-compatible single-path helper for active node."""
        paths = self.active_paths()
        return paths[0] if paths else []

    def subtree(self, line: int) -> list[Node]:
        """BFS from line over children edges, de-duplicated for multi-parent graphs."""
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
# Parser
# ---------------------------------------------------------------------------


def _parse_parents(record: dict, lineno: int) -> list[int]:
    """Support both schema styles: `parents` (new) and `parent` (legacy)."""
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

    # Keep order while removing duplicates.
    parents = list(dict.fromkeys(parents))

    if lineno in parents:
        raise ValueError(f"Line {lineno}: node cannot be its own parent")

    return parents


def load(path: str | Path) -> Graph:
    lines = Path(path).read_text(encoding="utf-8").splitlines()

    if len(lines) < 2:
        raise ValueError("JSONL must contain at least meta and checkpoint")

    meta = json.loads(lines[0])
    checkpoint = json.loads(lines[1])

    graph = Graph(meta=meta, checkpoint=checkpoint)

    for lineno, raw in enumerate(lines[2:], start=3):
        raw = raw.strip()
        if not raw:
            continue

        record = json.loads(raw)

        if record.get("type") == "tombstone":
            continue

        if record.get("type") != "node":
            continue

        node = Node(
            line=lineno,
            q=record["q"],
            a=record.get("a"),
            status=record.get("status", "complete"),
            parents=_parse_parents(record, lineno),
            tags=record.get("tags", []),
            semantic_refs=record.get("semantic_refs", []),
        )

        graph.nodes[lineno] = node

        for parent in node.parents:
            graph.children.setdefault(parent, []).append(lineno)

    return graph


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

SAMPLE_JSONL_MULTI_PARENT = """\
{"type":"meta","graph_id":"thread_poc_multi_parent","created_at":"2026-03-03T00:00:00Z","schema_version":2}
{"type":"checkpoint","active_node":6,"updated_at":"2026-03-03T00:20:00Z"}
{"type":"node","parents":[],"q":"What is a DAG?","a":"A directed acyclic graph.","status":"complete"}
{"type":"node","parents":[3],"q":"How is DAG different from a tree?","a":"A DAG allows shared descendants.","status":"complete"}
{"type":"node","parents":[3],"q":"Where is DAG useful?","a":"Build systems, pipelines, and versioning.","status":"complete"}
{"type":"node","parents":[4,5],"q":"Give an example with merged context.","a":null,"status":"pending","tags":["multi-parent"]}
{"type":"tombstone"}
"""


if __name__ == "__main__":
    import os
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
        f.write(SAMPLE_JSONL_MULTI_PARENT)
        tmp_path = f.name

    try:
        graph = load(tmp_path)

        print("=== Nodes ===")
        for line, node in graph.nodes.items():
            print(f"  Line {line:2d} | parents={node.parents} | status={node.status} | q={node.q[:30]}")

        print("\n=== Active Paths ===")
        for idx, path in enumerate(graph.active_paths(), start=1):
            path_text = " -> ".join(f"{node.line}:{node.q}" for node in path)
            print(f"  Path {idx}: {path_text}")

        print("\n=== Subtree from Line 4 ===")
        for node in graph.subtree(4):
            print(f"  Line {node.line} -> {node.q}")

    finally:
        os.unlink(tmp_path)
