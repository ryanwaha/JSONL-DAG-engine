可以，這份 `multi-par.py` 現在的流程可以這樣看。

```python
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

        print("\n=== Subtree from Line 3 ===")
        for node in graph.subtree(3):
            print(f"  Line {node.line} -> {node.q}")

    finally:
        os.unlink(tmp_path)


```


**Walkthrough**
1. 載入與模型定義  
`Node` 用 `parents: list[int]` 表示多父；`Graph` 同時維護 `nodes` 與反向索引 `children`。  
參考：[multi-par.py:26](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L26)、[multi-par.py:41](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L41)

2. 解析 parents（新舊 schema 相容）  
`_parse_parents` 先吃新格式 `parents`，沒有就回退舊格式 `parent`，再做型別檢查、去重、禁止 self-parent。  
參考：[multi-par.py:131](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L131)

3. 建圖  
`load()` 逐行讀 JSONL，過濾 tombstone/non-node，建立 `Node` 後放進 `graph.nodes`，再把每個 `parent -> child` 寫進 `graph.children`。  
參考：[multi-par.py:155](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L155)

4. 查詢路徑  
`active_paths()` 讀 checkpoint 的 `active_node`，呼叫 `paths_to_root()` 算出所有 root-first 路徑。  
參考：[multi-par.py:90](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L90)、[multi-par.py:50](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L50)

5. 子樹遍歷  
`subtree()` 用 BFS（`deque`）沿 `children` 往下走，`visited` 防止多父重複訪問同一節點。  
參考：[multi-par.py:102](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L102)

---

**演算法詳解**

`paths_to_root`（DFS 列舉所有父路徑）  
參考：[multi-par.py:50](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L50)

- 狀態：`dfs(current, stack, seen)`  
`stack` 是目前從目標往上走的路徑；`seen` 是當前遞迴分支的循環檢查集合。
- 進入節點：把 `node` push 到 `next_stack`。  
- 終止條件 A：`node.is_root`，把 `next_stack` 反轉成 root-first 存進答案。  
- 展開：對每個 parent 遞迴。  
- 終止條件 B：有 parents 但都不存在（例如被 tombstone），當作邊界路徑收斂。  
- 循環防護：`current in seen` 直接丟 `ValueError`。  

時間複雜度本質是「路徑列舉問題」：最壞情況會隨可行路徑數成長（可能指數級），這是多父 DAG 的正常特性。

`subtree`（BFS）  
參考：[multi-par.py:102](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L102)

- 佇列初始化為起點 line。  
- 每次 `popleft()` 一個節點，若訪問過就跳過。  
- 沒訪問過就加入結果，並把 children enqueue。  
- `visited` 保證每個節點最多處理一次。  

時間複雜度 `O(V + E)`（在可達子圖內）。

`_parse_parents`（輸入正規化）  
參考：[multi-par.py:131](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L131)

- schema 相容：`parents` 優先，否則用 `parent` 包成單元素 list。  
- 型別嚴格：必須是 `list[int]`，還特別排除 `bool`（Python 裡 `bool` 是 `int` 子類）。  
- 正規化：保留順序去重（`dict.fromkeys`）。  
- 安全約束：禁止自己指向自己。

---

用你 demo 資料的結果（`active_node=6`）會得到兩條路徑：  
`3 -> 4 -> 6` 與 `3 -> 5 -> 6`，這正是多父節點 6 的典型輸出。  
參考資料行：[multi-par.py:203](/c:/Users/ryanw/Documents/Visual%20Studio%202022/codes/jsonl/multi-par.py#L203)