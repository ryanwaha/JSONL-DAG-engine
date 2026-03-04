from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional 
import os


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Node:
    line: int                        # physical line number = uid
    q: str
    a: Optional[str]   
    sum: str
    parents: list[int] = field(default_factory=list)
    #status: str
    #tags: list[str] = field(default_factory=list)
    #semantic_refs: list[str] = field(default_factory=list)

    @property
    def is_root(self) -> bool:
        return len(self.parents) == 0
    
    def dump(self) -> str:
        """將 Node 轉為 JSONL 格式字串 (不包含 line, 自動加入 type)"""
        data = {
            "type": "node",
            "parents": self.parents,    
            "q": self.q,
            "a": self.a,
            "sum": self.sum,
        }
        return json.dumps(data, ensure_ascii=False)



@dataclass
class Graph:
    meta: dict
    checkpoint: dict
    nodes: dict[int, Node] = field(default_factory=dict)   # line -> Node
    children: dict[int, list[int]] = field(default_factory=dict)  # line -> [child lines]

    # ------------------------------------------------------------------
    # Traversal & Flattening (演算法新增)
    # ------------------------------------------------------------------
    def flattened_ancestors(self, line: int, include_self: bool = False) -> list[Node]:
        """
        尋回指定節點的所有祖先節點，並將多父節點 (Multi-parent) 的拓樸結構扁平化。
        使用後序 DFS 保證拓樸排序 (Topological Order)，確保父節點永遠在子節點前方。
        
        時間複雜度: O(V + E)，V=祖先節點數, E=祖先間的依賴邊數。
        """
        if line not in self.nodes:
            return []

        visited: set[int] = set()    # 優化：記錄已完成排序的節點，避免重複計算 (O(1) lookup)
        visiting: set[int] = set()   # 優化：記錄遞迴推疊中的節點，用於偵測循環依賴 (Cycle detection)
        topo_order: list[Node] =[]

        def dfs(current: int) -> None:
            if current in visited:
                return
            if current in visiting:
                raise ValueError(f"Cycle detected involving line {current}")
            
            visiting.add(current)
            
            node = self.nodes.get(current)
            if node is not None:
                # 1. 後序遍歷：優先解析所有依賴 (父節點)
                for parent in node.parents:
                    dfs(parent)
                # 2. 依賴解析完畢後，才將自己加入序列中
                topo_order.append(node)
                
            visiting.remove(current)
            visited.add(current)

        target_node = self.nodes.get(line)
        if target_node:
            # 遍歷其所有直接父節點以收集所有祖先
            for p in target_node.parents:
                dfs(p)
                
            if include_self:
                topo_order.append(target_node)

        return topo_order


    def paths_to_root(self, line: int) -> list[list[Node]]:
        if line not in self.nodes:
            return []

        paths: list[list[Node]] =[]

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

        dfs(line,[], set())
        return paths

    def path_to_root(self, line: int) -> list[Node]:
        paths = self.paths_to_root(line)
        return paths[0] if paths else []

    def active_paths(self) -> list[list[Node]]:
        active_line = self.checkpoint.get("active_node")
        if active_line is None:
            return[]
        return self.paths_to_root(active_line)

    def subtree(self, line: int) -> list[Node]:
        result: list[Node] =[]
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
            for child in self.children.get(current,[]):
                if child not in visited:
                    queue.append(child)

        return result


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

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


def load(path: str | Path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()

    if len(lines) < 2:
        raise ValueError("JSONL must contain at least meta and checkpoint")

    meta = json.loads(lines[0])
    checkpoint = json.loads(lines[-1])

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
            parents=_parse_parents(record, lineno),
            sum=record.get("sum") 
            
        )

        graph.nodes[lineno] = node

        for parent in node.parents:
            graph.children.setdefault(parent,[]).append(lineno)

    return graph, lines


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


def test():    
    path = "demo.jsonl"

    graph, raw = load(path)

#    print("=== Nodes ===")
#    for line, node in graph.nodes.items():
#        print(f"  Line {line:2d} | parents={node.parents} | status={node.status} | q={node.q[:30]}")

    print("\n=== Active Paths (Original) ===")
    for idx, path_nodes in enumerate(graph.active_paths(), start=1):
        path_text = " -> ".join(f"{node.line}:{node.q}" for node in path_nodes)
        print(f"  Path {idx}: {path_text}")

    print("\n=== Flattened Ancestors for Line 12 (New Topology Flattening) ===")
    # 測試新的扁平化演算法
    flattened = graph.flattened_ancestors(12, include_self=True)
    for node in flattened:
        print(f"  Line {node.line} | parents={node.parents} -> {node.q}")

if __name__ == "__main__":
    test()