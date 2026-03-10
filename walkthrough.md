# 深度漫遊：JSONL + DAG 對話引擎設計與實作

本文檔逐章講解此引擎的設計哲學、核心算法、與實戰流程。適合想深入理解或自己修改、擴展的開發者。

---

## 第一章：設計哲學

### 1.1 問題背景：為什麼 DAG？

大多數對話系統（ChatGPT、Claude）儲存為線性序列：
```
User: Q1
Model: A1
User: Q2 (follow-up on A1)
Model: A2
...
```

但實際推理過程往往非線性：
```
Initial insight
    ↙ Path A          ↘ Path B
  dead end         promising
                        ↓
                    deeper explore
                        ↓
                    back to fork
                     (combine)
                        ↓
                    final answer
```

**DAG（Directed Acyclic Graph）自然表達這個結構**：
- 每個節點可有多個父節點（merge）
- 邊方向明確（因果），無環
- 完全記錄「為何從 A 轉向 B」的路徑

### 1.2 核心設計決策

#### 決策 1：Append-only 儲存

**選擇**：新數據永遠追加，不改寫歷史

**為什麼**：
- ✅ 完整審計日誌（沒有隱藏的修改）
- ✅ 分散式友好（可同步）
- ✅ 故障恢復簡單
- ❌ 檔案會不斷增長（但有 maintain 清理）

**實現**：
- 新 node / session / tombstone 都靠 `append_raw()` 追加
- 唯一例外：`maintain()` 執行時會做全檔重寫（明確操作，非偷偷改）

#### 決策 2：軟刪除（Tombstone + Placeholder）

**選擇**：刪除節點時，不移除它，改為標記 + 替換為 placeholder

**為什麼**：
- ✅ DAG 連通性保持（父子連接不斷裂）
- ✅ 路徑可追溯（即使看到 deleted node，還能知道誰指向它）
- ❌ 檔案有「死亡」節點佔空間（需定期 compact）

**流程**：
```
原始 JSONL:
{"type": "node", "id": "01ARZ", "q": "...", "parents": [...]}

刪除 01ARZ:
append {"type": "tombstone", "target_id": "01ARZ"}

load_raw() 時:
發現 01ARZ 被 tombstone 標記
→ 轉成 placeholder: Node(q="[deleted 01ARZ]", a=None, ...)
→ 保留 parents 連接
```

#### 決策 3：ULID 而非行號

**選擇**：使用 26 字元 ULID（全序、時間偏序、可排序）

**為什麼**：
- ✅ 全局唯一（多進程安全理論上可行）
- ✅ 前 8 字元作 CLI 前綴查詢
- ✅ 時間順序編碼（時序可靠）
- ✅ 不依賴檔案結構（可重排、分割）

**交換**：比起舊的「行號 ID」稍複雜，但更靈活。

#### 決策 4：三層壓縮

**動機**：LLM 會逐漸上下文長度，需要總結。但又要保留細節。

**三層策略**：
1. **Layer 1（同步 sum）**：每次 ask，模型一併生成一行摘要
2. **Layer 2（異步分支壓縮）**：離開分支時，自動生成「分支摘要節點」
3. **Layer 3（會話敘述）**：會話結束時，一句話總結本次會話

詳見第四章。

### 1.3 不變量（Invariants）

系統必須維持的性質：

#### I1：Single ROOT
- 圖有且只有一個無父節點
- 新圖建立時自動生成一個空 root（若 parents=[]）
- Root 不可刪除

#### I2：Append-only
- 正常操作（ask / merge / delete）只追加 append
- 維護操作（compact / reorder）會全檔重寫，但是明確的、異步的

#### I3：WYSIWYS（What You See Is What You Store）
- 只儲存使用者看得見的內容
- 不儲存 CoT（chain-of-thought）、中間計算、API 原始回應
- Prompt 本身存在 prompt.md（inspect 用），不存 JSONL

#### I4：Soft delete with placeholder
- 刪除後的節點變成 placeholder，不消失
- 所有指向它的父連接仍有效

---

## 第二章：資料層（file_handler.py）

### 2.1 JSONL 結構

檔案分五種 record type：

#### Type 1: meta
```json
{
  "type": "meta",
  "graph_id": "my_graph",
  "created_at": "2026-03-10T12:34:56.789123+00:00",
  "schema_version": 1
}
```
- 一個檔案最多一筆
- 檔案初始化時寫入
- 不可修改

#### Type 2: node
```json
{
  "type": "node",
  "id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
  "parents": ["01ARY3NDEKTSV4RRFFQ69G5FAV"],
  "q": "What is a DAG?",
  "a": "A directed acyclic graph is...",
  "sum": "DAG = nodes + edges, no cycles",
  "created_at": "2026-03-10T12:35:00+00:00",
  "compressed": false
}
```

**壓縮節點**（Layer 2）額外欄位：
```json
{
  "compressed": true,
  "keyword": ["DAG", "graph theory", "topological sort"],
  "scope": ["01ARY...", "01ARZ...", ...]  // 包含的節點 ID
}
```

#### Type 3: session
```json
{
  "type": "session",
  "session_id": "sess_01ARZ...",
  "active_node": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
  "started_at": "2026-03-10T12:00:00+00:00",
  "ended_at": "2026-03-10T13:00:00+00:00",
  "narrative": "用戶探討了 DAG 的基本概念與實現方式"
}
```

- 會話開始時建立 `session_id`（init Graph 時）
- 會話結束時（`exit` 命令）写入完整 record
- `narrative` 選填（由 Layer 3 壓縮提供）

#### Type 4: tombstone
```json
{
  "type": "tombstone",
  "target_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
  "reason": "node_deleted",
  "deleted_at": "2026-03-10T12:40:00+00:00"
}
```

- 刪除時追加
- `load_raw()` 掃描找出所有被標記的節點 ID
- Undo/redo cache 被新操作覆蓋時，也會寫 tombstone

#### Type 5: topology（索引紀錄）
```json
{
  "type": "topology",
  "edges": [
    ["root", "01ARY..."],
    ["01ARY...", "01ARZ..."],
    ...
  ],
  "line_index": {
    "root": 2,
    "01ARY...": 4,
    "01ARZ...": 6
  },
  "roots": ["root"],
  "updated_at": "2026-03-10T13:00:00+00:00"
}
```

- `maintain()` 結束時自動寫入
- 快速查詢邊與節點位置（暫未使用，保留予優化用）

### 2.2 ULID 與前綴查詢

```python
from ulid import ULID

def generate_id() -> str:
    return str(ULID())  # 例: "01ARZ3NDEKTSV4RRFFQ69G5FAV"

# CLI 會用前 8 字元查詢
"01ARZ3ND" → 可比對所有節點，找到唯一匹配
```

ULID 格式：
```
01ARZ3NDEKTSV4RRFFQ69G5FAV
│││││││││││││││││││││││││││
│││││││││││││││││││││││││││
123456789012345678901234567
├─────────┤ timestamp (8 chars)
└─────────────────────────┤ random (16 chars)
```

好處：
- 前 8 字元編碼時間，自然有序
- 可當前綴快速匹配（大多情況下足夠區分）

### 2.3 load_raw() 的解析流程

```python
def load_raw(path: str | Path) -> LoadResult:
    # LoadResult 包含：
    # - meta: dict
    # - active_node: str | None （最後一個 session.active_node）
    # - node_records: dict[str, dict]
    # - deleted_ids: set[str]
    # - session_records: list[dict]
```

**步驟**：
1. 逐行讀取並解析 JSON
2. 遇 `type == "meta"` → 儲存
3. 遇 `type == "session"` → 提取 `active_node`，保存 full record
4. 遇 `type == "tombstone"` → 將 `target_id` 加入 `deleted_ids`
5. 遇 `type == "node"` → 儲存到 `node_records`
6. 返回 LoadResult，由 `_assemble_graph()` 轉成 Graph

**代碼示意**：
```python
for line in jsonl_lines:
    record = json.loads(line)

    if record["type"] == "meta":
        meta = record
    elif record["type"] == "session":
        active_node = record.get("active_node")
        session_records.append(record)
    elif record["type"] == "tombstone":
        deleted_ids.add(record.get("target_id"))
    elif record["type"] == "node":
        node_records[record["id"]] = {
            "q": record["q"],
            "a": record.get("a"),
            "sum": record.get("sum"),
            "parents": record.get("parents", []),
            "created_at": record.get("created_at", ""),
            "compressed": record.get("compressed", False),
            "keyword": record.get("keyword", []),
            "scope": record.get("scope", []),
        }

return LoadResult(meta, active_node, node_records, deleted_ids, session_records)
```

### 2.4 從 LoadResult 到 Graph

`dag_engine._assemble_graph()` 負責：

```python
def _assemble_graph(result: LoadResult) -> Graph:
    graph = Graph(meta=result.meta, active_node=result.active_node)

    # 遍歷每個 node record，轉成 Node 物件
    for node_id in sorted(result.node_records):
        record = result.node_records[node_id]

        if node_id in result.deleted_ids:
            # 軟刪除：轉成 placeholder
            node = Node(
                id=node_id,
                q=f"[deleted {node_id[:8]}]",
                a=None,
                sum="placeholder for deleted node",
                parents=record["parents"],
                ...
            )
        else:
            # 正常節點
            node = Node(
                id=node_id,
                q=record["q"],
                a=record["a"],
                sum=record["sum"],
                parents=record["parents"],
                ...
            )

        graph.nodes[node_id] = node

    # 重建 children 反向索引
    for node_id, node in graph.nodes.items():
        for parent in node.parents:
            graph.children.setdefault(parent, []).append(node_id)

    return graph
```

**結果**：內存中得到完整的 Graph 物件，可供查詢與修改。

---

## 第三章：DAG 引擎（dag_engine.py）

### 3.1 Graph 與 Node 數據結構

```python
@dataclass
class Node:
    id: str
    q: str                              # 問題
    a: Optional[str]                    # 回答
    sum: Optional[str]                  # 摘要
    parents: list[str] = field(default_factory=list)
    created_at: str = ""                # ISO 8601 timestamp
    compressed: bool = False            # Layer 2 壓縮標記
    keyword: list[str] = field(default_factory=list)  # 關鍵詞
    scope: list[str] = field(default_factory=list)    # 包含的節點 ID

    @property
    def is_root(self) -> bool:
        return len(self.parents) == 0

@dataclass
class Graph:
    meta: dict
    active_node: Optional[str]           # 當前活躍節點 ID
    nodes: dict[str, Node] = field(default_factory=dict)
    children: dict[str, list[str]] = field(default_factory=dict)  # 反向索引
    session_id: str = field(default_factory=generate_id)
    started_at: str = field(default_factory=_utc_now)
    session_records: list[dict] = field(default_factory=list)
```

### 3.2 核心算法

#### 算法 A：flattened_ancestors() — 後序 DFS

**目的**：得到某節點的所有祖先，按拓樸順序排列

**時間複雜度**：O(V + E)（v = 可達祖先數，e = 邊數）

```python
def flattened_ancestors(self, node_id: str, include_self: bool = False) -> list[Node]:
    visited: set[str] = set()
    visiting: set[str] = set()
    topo_order: list[Node] = []

    def dfs(current: str) -> None:
        if current in visited:
            return
        if current in visiting:
            raise ValueError(f"Cycle detected at {current}")

        visiting.add(current)
        for parent in self.nodes[current].parents:
            dfs(parent)
        visiting.remove(current)
        visited.add(current)
        topo_order.append(self.nodes[current])

    # 對目標節點的每個父項進行 DFS
    target = self.nodes.get(node_id)
    for parent in target.parents:
        dfs(parent)

    if include_self:
        topo_order.append(target)

    return topo_order
```

**用途**：
- `ask` 時：用 main path（active_node 的 flattened_ancestors）組 prompt
- 時間流（time flow）

**示例**：
```
     root
      / \
    n1   n2
    /      \
   n3      n4
    \     /
     \   /
      n5

flattened_ancestors(n5, include_self=True)
= [root, n1, n3, n2, n4, n5]  // 後序拓樸排列
```

#### 算法 B：paths_to_root() — 枚舉所有路徑

**目的**：列舉某節點到任何 root 的所有路徑

**時間複雜度**：O(路徑數)（最壞指數級，但 DAG 多數情況路徑數有限）

```python
def paths_to_root(self, node_id: str) -> list[list[Node]]:
    paths: list[list[Node]] = []

    def dfs(current: str, stack: list[Node], seen: set[str]) -> None:
        if current in seen:
            raise ValueError(f"Cycle at {current}")

        node = self.nodes.get(current)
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
```

**用途**：
- `paths` 命令顯示所有路徑
- 診斷 DAG 結構

**示例**：
```
     root
      / \
    n1   n2
    /     \
   n3     n4
    \     /
     n5 /

paths_to_root(n5)
= [
    [root, n1, n3, n5],
    [root, n2, n4, n5]
  ]
```

#### 算法 C：detect_abandoned_branch() — 分支檢測

**目的**：檢測當從節點 A 切換到節點 B 時，有哪些節點在 A 的祖先路徑上但不在 B 的祖先路徑上

**用途**：觸發 Layer 2 壓縮

```python
def detect_abandoned_branch(
    graph: Graph,
    old_active: str,
    new_active: str
) -> list[Node]:
    if old_active == new_active:
        return []

    # old_active 的所有祖先（含自己）
    old_ancestor_ids = {n.id for n in graph.flattened_ancestors(old_active, include_self=True)}

    # C1: new_active 是 old_active 的祖先？→ same-path backtracking，不壓縮
    if new_active in old_ancestor_ids:
        return []

    # new_active 的所有祖先（含自己）
    new_ancestor_ids = {n.id for n in graph.flattened_ancestors(new_active, include_self=True)}

    # old_active 路徑上，但不在 new_active 路徑上的節點
    old_path = graph.flattened_ancestors(old_active, include_self=True)
    return [
        n for n in old_path
        if n.id not in new_ancestor_ids
        and not n.compressed
        and not n.q.startswith("[deleted")
    ]
```

**示例**：
```
     root
      / \
    branch_a (n1)  branch_b (n2)
    /           \
   a1            \
   /              \
  a2         →    (切換到 n2)

detect_abandoned_branch(a2, n2)
= [a1, a2]  // 這條分支被拋棄，應該壓縮
```

#### 算法 D：subtree() — BFS 子樹

**目的**：找某節點的所有後代

**時間複雜度**：O(V + E)（子樹範圍）

```python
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
        result.append(node)

        for child in self.children.get(current, []):
            if child not in visited:
                queue.append(child)

    return result
```

**用途**：
- prompt_builder 找 side branches（詳見第五章）
- 視覺化子樹

### 3.3 事務語義

三個主要寫操作的順序很重要：

#### 操作 1：append_node

```python
def append_node(graph, path, q, a, sum_text, parents) -> Node:
    # 驗證 parents 存在
    missing = [p for p in parents if p not in graph.nodes]
    if missing:
        raise ValueError(f"Parent(s) not found: {missing}")

    # 強制 Single ROOT：若 parents=[], 檢查是否已有 root
    if not parents:
        existing_roots = [n for n in graph.nodes.values() if n.is_root]
        if existing_roots:
            raise ValueError("Graph already has a root. Only one root allowed.")

    # 生成新節點
    node = Node(
        id=generate_id(),
        q=q, a=a, sum=sum_text,
        parents=parents,
        created_at=_utc_now()
    )

    # 內存更新
    graph._register_node(node)  # 加入 nodes 與 children

    # 持久化
    file_handler.append_raw(path, node.to_record())

    return node
```

**順序保證**：
1. 記憶體先更新（以供後續操作檢查）
2. 再寫檔（append-only）

#### 操作 2：delete_node

```python
def delete_node(graph, path, target_id) -> dict:
    if target_id not in graph.nodes:
        raise ValueError(f"Node {target_id} not found")

    node = graph.nodes[target_id]

    if node.q.startswith("[deleted"):
        return {"already_deleted": True}

    # Single ROOT 約束
    if node.is_root:
        raise ValueError("Cannot delete root. Root is required for integrity.")

    # 標記為刪除（記憶體）
    graph._mark_deleted(target_id)  # q = "[deleted ...]", a = None

    # 寫 tombstone（持久化）
    tombstone = {
        "type": "tombstone",
        "target_id": target_id,
        "reason": "node_deleted",
        "deleted_at": _utc_now(),
    }
    file_handler.append_raw(path, tombstone)

    return {
        "already_deleted": False,
        "is_branch": len(graph.children.get(target_id, [])) > 1,
        "is_merge": len(node.parents) > 1
    }
```

**設計**：
- 雙步驟：先改記憶體（placeholder），再寫檔（tombstone）
- Placeholder 讓子節點仍能找到父連接
- Tombstone 是恢復與 maintain 的參考

#### 操作 3：switch_active 與壓縮

```python
def switch_active(graph, path, target_id, compression_callback=None) -> Node | None:
    # 驗證目標
    if target_id not in graph.nodes:
        raise ValueError(f"Node {target_id} not found")

    target = graph.nodes[target_id]
    if target.compressed:
        raise ValueError(f"{target_id} is a compression node.")

    # 記下舊活躍節點
    old_active = graph.active_node

    # 更新（記憶體）
    graph.active_node = target_id

    # 檢測廢棄分支，如有則壓縮
    if compression_callback and old_active and old_active != target_id:
        branch = detect_abandoned_branch(graph, old_active, target_id)
        if branch:
            result = compression_callback.compress(branch)  # 呼叫模型
            leaf_id = branch[-1].id
            scope_ids = [n.id for n in branch]
            # 追加壓縮節點
            cnode = append_compression_node(graph, path, leaf_id, result, scope_ids)
            return cnode

    return None
```

**流程**：
1. 驗證 → 2. 更新記憶體 → 3. 檢測廢棄分支 → 4. 模型壓縮 → 5. 寫檔

### 3.4 Maintain 維護管道

```python
def maintain(path, operations=None) -> None:
    """
    Default: compact → reorder → rebuild_index
    """
    ops = operations or ["compact", "reorder", "rebuild_index"]

    # 讀檔
    lines = Path(path).read_text().splitlines()
    graph = _assemble_graph(file_handler.load_raw(path))

    line_index = {}
    for op in ops:
        if op == "compact":
            lines, graph = _compact(lines, graph)
        elif op == "reorder":
            lines = _reorder(lines, graph)
        elif op == "rebuild_index":
            line_index = _build_line_index(lines)

    # 生成 topology 索引
    topology = _build_topology_record(graph, line_index)
    lines.append(json.dumps(topology, ensure_ascii=False))

    # 全檔重寫
    file_handler.rewrite(path, lines)
```

#### 步驟 1：compact（清理孤立 tombstone 葉子）

```python
def _compact(lines, graph):
    # 找出所有「被 tombstone 標記 + 沒有子節點」的節點
    leaf_tombstoned = {
        nid for nid, node in graph.nodes.items()
        if node.q.startswith("[deleted") and not graph.children.get(nid)
    }

    if not leaf_tombstoned:
        return lines, graph

    # 過濾掉這些節點與其 tombstone
    new_lines = []
    for line in lines:
        record = json.loads(line)
        if record.get("type") == "node" and record.get("id") in leaf_tombstoned:
            continue  # 跳過
        if record.get("type") == "tombstone" and record.get("target_id") in leaf_tombstoned:
            continue
        new_lines.append(line)

    # 從圖中移除
    for nid in leaf_tombstoned:
        graph.nodes.pop(nid)
        # ... 更新 children 反向索引

    return new_lines, graph
```

**設計**：只刪除葉子（無子節點），避免斷裂連接。

#### 步驟 2：reorder（拓樸排序）

```python
def _reorder(lines, graph):
    # 分類：meta / node / tombstone / session
    meta_lines = []
    node_lines = {}
    tombstone_lines = []
    session_lines = []

    for line in lines:
        record = json.loads(line)
        rtype = record.get("type")
        if rtype == "meta":
            meta_lines.append(line)
        elif rtype == "node":
            node_lines[record["id"]] = line
        elif rtype == "tombstone":
            tombstone_lines.append(line)
        elif rtype == "session":
            session_lines.append(line)
        # topology 線被丟棄（會重新生成）

    # 依拓樸順序排列 node
    depths = _node_depths(graph)
    sorted_ids = sorted(node_lines.keys(), key=lambda nid: (depths.get(nid, 0), nid))
    sorted_node_lines = [node_lines[nid] for nid in sorted_ids]

    return meta_lines + sorted_node_lines + tombstone_lines + session_lines
```

**好處**：每次都能得到一致的排序，便於版本控制与調試。

#### 步驟 3：rebuild_index + topology record

```python
def _build_line_index(lines):
    index = {}
    for lineno, line in enumerate(lines, start=1):
        record = json.loads(line)
        if record.get("type") == "node":
            index[record["id"]] = lineno
    return index

def _build_topology_record(graph, line_index):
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
```

**用途**：快速查詢邊和節點位置，避免重複掃描檔案。

---

## 第四章：壓縮層與會話（cli.py + agent.py）

### 4.1 三層壓縮系統

#### Layer 1：同步 sum

每次 `ask` 時，模型返回 `AgentResponse(message, summary)`。

```python
def _cmd_ask(state, args):
    query = " ".join(args)

    # 組 prompt
    prompt = state.prompt_builder.build(
        query=query,
        graph=graph,
        active_node=graph.active_node,
        strategy="main_path"
    )

    # 呼叫模型
    response = generate(prompt)  # → AgentResponse(message, summary)

    # 追加節點（含 sum）
    node = append_node(
        graph, path,
        q=query,
        a=response.message,
        sum_text=response.summary,  # ← Layer 1
        parents=[graph.active_node] if graph.active_node else []
    )

    graph.active_node = node.id
```

#### Layer 2：異步分支壓縮

`switch_active` 檢測到廢棄分支時自動壓縮：

```python
def switch_active(graph, path, target_id, compression_callback):
    old_active = graph.active_node
    graph.active_node = target_id

    # 偵測廢棄分支
    branch = detect_abandoned_branch(graph, old_active, target_id)
    if not branch:
        return None

    # 呼叫壓縮（可用 LLM 或 stub）
    result = compression_callback.compress(branch)

    # 生成壓縮節點
    cnode = append_compression_node(
        graph, path,
        branch_leaf_id=branch[-1].id,
        result=result,  # CompressionResult(summary, keyword)
        scope_ids=[n.id for n in branch]
    )

    return cnode
```

**壓縮節點特點**：
- `q = "[compressed branch summary]"`
- `a = None`
- `compressed = True`
- `keyword` 和 `scope` 被填充
- 掛在分支末尾（parent = branch leaf）

#### Layer 3：會話敘述

`exit` 時調用 `_generate_session_narrative()`:

```python
def _generate_session_narrative(graph) -> str | None:
    # 找本 session 建立的節點
    session_nodes = [
        n for n in graph.nodes.values()
        if n.created_at >= graph.started_at
        and not n.q.startswith("[deleted")
        and not n.compressed
        and n.sum
    ]

    if not session_nodes:
        return None

    # 用 L1 sum 生成敘述
    sums = [n.sum for n in session_nodes]
    prompt = (
        "Summarize this session in 1-2 sentences: "
        + "\n".join(f"- {s}" for s in sums)
    )

    try:
        resp = generate(prompt)
        return resp.summary
    except Exception:
        # fallback: 連接 sum
        return " | ".join(sums)
```

**流程**：
```
ask → Layer 1 (sum)
switch （離開分支）→ Layer 2 (compression node)
exit → Layer 3 (session.narrative)
```

### 4.2 Undo/Redo 單層設計

#### 狀態機

```
初始：undo_entry=None, redo_entry=None

ask/merge
  ↓
undo_entry = UndoEntry(node)
redo_entry = None

undo
  ↓
undo_entry = None
redo_entry = UndoEntry(node)

redo
  ↓
undo_entry = UndoEntry(node)
redo_entry = None

新 ask/merge（覆蓋 redo）
  ↓
undo_entry = UndoEntry(node)
redo_entry = None
_flush_redo_cache(state, path)  // 寫 tombstone
```

#### 實現細節

```python
def _cmd_undo(state, _):
    if state.undo_entry is None:
        print("nothing to undo")
        return True

    entry = state.undo_entry
    state.undo_entry = None
    state.redo_entry = entry

    graph = state.graph
    node = entry.node

    # 從記憶體移除（不寫檔）
    graph.nodes.pop(node.id, None)
    for parent in node.parents:
        siblings = graph.children.get(parent, [])
        if node.id in siblings:
            siblings.remove(node.id)

    # 回復 active_node
    graph.active_node = entry.prev_active

    print(f"undone: {node.id[:8]}")
    return True


def _cmd_redo(state, _):
    if state.redo_entry is None:
        print("nothing to redo")
        return True

    entry = state.redo_entry
    state.redo_entry = None
    state.undo_entry = entry

    graph = state.graph

    # 恢復到記憶體
    graph._register_node(entry.node)
    graph.active_node = entry.node.id

    print(f"redone: {entry.node.id[:8]}")
    return True


def _flush_redo_cache(state, path):
    """新操作時清除 redo 緩存，寫 tombstone"""
    if state.redo_entry is None:
        return
    write_tombstone(path, state.redo_entry.node.id)
    state.redo_entry = None
```

**特點**：
- In-memory only（undo/redo 只在記憶體）
- 新操作時才寫 tombstone（延遲寫）
- Exit 時强制 flush（保證淨化）

### 4.3 LLM 適配（agent.py）

#### 雙後端設計

```python
def _get_backend() -> str:
    """Return 'ollama' (default) or 'gemini'"""
    return os.getenv("LLM_BACKEND", "ollama")


def generate(prompt: str) -> AgentResponse:
    backend = _get_backend()
    if backend == "ollama":
        return _build_ollama_model(AgentResponse).invoke(prompt)
    elif backend == "gemini":
        return _build_gemini_model(AgentResponse).invoke(prompt)
    else:
        raise AgentError(f"Unknown backend: {backend}")
```

#### Ollama 後端（小模型友好）

```python
def _build_ollama_model(schema: type):
    model_name = os.getenv("OLLAMA_MODEL", "qwen3.5-2b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")

    raw_model = ChatOpenAI(
        model=model_name,
        base_url=base_url,
        api_key=SecretStr("ollama"),  # Ollama ignores this, but ChatOpenAI requires non-None
        model_kwargs={"response_format": {"type": "json_object"}},
    )

    # 注入格式指令
    instruction = (
        '\n\nRespond ONLY with a JSON object:\n'
        '{"message": "<your full reply>", "summary": "<one sentence summary>"}'
    )

    class OllamaWrapper:
        def invoke(self, prompt: str) -> AgentResponse:
            result = raw_model.invoke(prompt + instruction)
            text = result.content
            data = json.loads(text)
            # 容錯解析（小模型常發明自己的欄位名）
            msg = data.get("message") or data.get("response") or ...
            sm = data.get("summary") or ...
            return AgentResponse(message=str(msg), summary=str(sm))

    return OllamaWrapper()
```

**要點**：
- `api_key=SecretStr("ollama")` 滿足 Pylance 類型檢查 + ChatOpenAI 運行時驗證
- 不用 `with_structured_output`（小模型常不遵守 JSON schema）
- 改用 prompt 注入 + 容錯解析

#### Gemini 後端

```python
def _build_gemini_model(schema: type):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise AgentError("GEMINI_API_KEY not set")

    model = ChatGoogleGenerativeAI(
        model="gemini-2.5-flash-lite",
        api_key=api_key,
        temperature=0.7,
    )

    structured = model.with_structured_output(schema)
    return structured
```

**優勢**：
- `with_structured_output` 可靠（Gemini 支持 JSON schema）
- 更精確的輸出

### 4.4 CompressionCallback 注入

```python
class CompressionCallback(Protocol):
    def compress(self, nodes: list[Node]) -> CompressionResult:
        ...


class LlmCompressionCallback:
    def compress(self, nodes: list[Node]) -> CompressionResult:
        text = "\n".join(f"Q: {n.q}\nA: {n.a}" for n in nodes if n.a)
        prompt = "Compress this branch: " + text

        try:
            resp = generate_compression(prompt)
            return CompressionResult(summary=resp.summary, keyword=resp.keyword)
        except Exception:
            # Fallback to L1 sums
            sums = [n.sum for n in nodes if n.sum]
            return CompressionResult(summary=" | ".join(sums), keyword=[])


class StubCompressionCallback:
    def compress(self, nodes: list[Node]) -> CompressionResult:
        sums = [n.sum for n in nodes if n.sum and not n.q.startswith("[deleted")]
        return CompressionResult(
            summary=" | ".join(sums) if sums else "(empty branch)",
            keyword=[]
        )
```

**CLI 使用**：
```python
@dataclass
class CliState:
    compression_callback: LlmCompressionCallback = field(default_factory=LlmCompressionCallback)
    # 可於初始化時替換為 StubCompressionCallback() 進行離線測試
```

---

## 第五章：Prompt 工程（prompt_builder.py）

### 5.1 XML 標記體系

最終 prompt 結構：
```xml
{system_instructions}

<conversation>
<turn id="01ARZ" parents="root">
Q: What is DAG?
A: A directed acyclic graph is...
</turn>
<turn id="01ARY" parents="01ARZ">
Q: How to traverse it?
A: Use DFS or BFS...
<side_branch sum="分支總結" keyword="key1,key2" />
</turn>
</conversation>

<narrative>
[2026-03-08] 用戶討論了 DAG 基本概念
[Current] DAG 定義 | 遍歷方法
</narrative>

<user_query>
現在新的提問
</user_query>
```

### 5.2 ContextStrategy 擴展點

```python
class ContextStrategy(Protocol):
    def collect(self, graph: Graph, active_node: str | None) -> list[Node]:
        ...


class MainPathStrategy:
    """預設：active → root"""
    def collect(self, graph, active_node):
        if active_node is None:
            return []
        return graph.path_to_root(active_node)


# 可擴展：
class SubtreeStrategy:
    def collect(self, graph, active_node):
        if active_node is None:
            return []
        return graph.subtree(active_node)


class SlidingWindowStrategy:
    def collect(self, graph, active_node):
        # 最後 N 個節點
        nodes = sorted(graph.nodes.values(), key=lambda n: n.created_at)
        return nodes[-10:]
```

**使用**：
```python
builder = PromptBuilder()
builder.register_strategy("subtree", SubtreeStrategy())
prompt = builder.build(query="...", graph=graph, strategy="subtree")
```

### 5.3 時間流渲染

#### Part A：歷史會話敘述

```python
def _render_time_flow(self, graph):
    static_lines = []

    # 遍歷每個 session.narrative
    for session in graph.session_records:
        narrative = session.get("narrative")
        if narrative:
            date = session.get("ended_at", "")[:10]
            static_lines.append(f"[{date}] {narrative}")

    # Part B：當前會話 L1 sum（最後 5 個）
    current_nodes = [
        n for n in self._collect_time_flow_nodes(graph)
        if n.created_at and n.created_at >= graph.started_at
    ]
    if current_nodes:
        current_sums = [n.sum for n in current_nodes[-5:] if n.sum]
        if current_sums:
            dynamic_lines.append(f"[Current] {' | '.join(current_sums)}")

    # 組合
    lines = ["<narrative>"] + static_lines + dynamic_lines + ["</narrative>"]
    return "\n".join(lines)
```

**結果示例**：
```xml
<narrative>
[2026-03-08] 用戶討論了 DAG 基本概念，深入到拓樸排序
[2026-03-09] 探討了實際應用：dependency graph 和 build system
[Current] DAG 定義 | 遍歷演算法 | 應用場景
</narrative>
```

### 5.4 Side Branch 渲染

```python
def _find_side_branches(self, graph, main_path_ids):
    """Map branch_point_id → list[Node]"""
    result = {}

    for nid in main_path_ids:
        # 找此節點的子節點中，不在主路徑上的
        sibling_ids = [c for c in graph.children.get(nid, []) if c not in main_path_ids]

        for sib_id in sibling_ids:
            subtree = graph.subtree(sib_id)

            # 優先使用壓縮節點（Layer 2）
            comp = next((n for n in subtree if n.compressed), None)
            if comp:
                result.setdefault(nid, []).append(comp)
            else:
                # Fallback to L1 sum nodes
                branch_nodes = [n for n in subtree if n.sum and not n.q.startswith("[deleted")]
                if branch_nodes:
                    result.setdefault(nid, []).extend(branch_nodes)

    return result
```

**在 prompt 中的呈現**：
```xml
<turn id="01ARZ" parents="root">
Q: What is DAG?
A: A directed acyclic graph...
<side_branch sum="另一條分支探討了圖論應用" keyword="application,trees" />
<side_branch sum="還有個死胡同分支（已壓縮）" />
</turn>
```

### 5.5 prompt.md dump 機制

```python
@dataclass
class PromptBuilder:
    prompt_dump_path: Path | None = field(default_factory=lambda: Path("prompt.md"))

    def build_from_nodes(self, query, nodes, graph=None):
        # ... 組裝 prompt ...
        prompt = "\n\n".join(sections)

        # Dump 供檢查
        if self.prompt_dump_path:
            self.prompt_dump_path.write_text(prompt, encoding="utf-8")

        return prompt
```

**用途**：每次 ask 後，`prompt.md` 會被覆寫，用戶可檢視最後一次發給模型的確切內容。

---

## 第六章：LLM 適配與後端

### 6.1 Ollama vs Gemini 的選擇

| 面向 | Ollama | Gemini |
|------|--------|---------|
| 模型大小 | 2B-70B 本地 | 雲端服務 |
| 延遲 | 毫秒級（本地） | 秒級（網路） |
| 成本 | 0（自己算力） | 按 token 計費 |
| 語言支持 | 中英良好 | 多語言優秀 |
| JSON schema | 不可靠 | 可靠 |
| 推薦用途 | 開發、測試、隱私 | 生產、高品質 |

### 6.2 錯誤轉譯

```python
def generate(prompt: str) -> AgentResponse:
    try:
        backend = _get_backend()
        if backend == "ollama":
            model = _build_ollama_model(AgentResponse)
        else:
            model = _build_gemini_model(AgentResponse)
        return model.invoke(prompt)
    except requests.exceptions.ConnectionError:
        raise AgentError("Failed to connect to LLM. Check network and model service.")
    except ValueError as e:
        if "getaddrinfo failed" in str(e) or "11001" in str(e):
            raise AgentError("DNS resolution failed. Check OLLAMA_BASE_URL.")
        raise
    except Exception as e:
        raise AgentError(f"LLM invocation failed: {e}")
```

---

## 第七章：實戰案例（5 個完整流程）

### 案例 1：單線探索

**目標**：建立簡單線性對話

```bash
jsonl> new demo
Created and opened: demo.jsonl

jsonl(demo.jsonl)> ask What is machine learning?
[01ARZ3ND...] Machine learning is...
summary: ML = learning from data without explicit programming

jsonl(demo.jsonl)> ask Give me an example
[01ARY4EF...] Example: image classification...
summary: Practical ML application example

jsonl(demo.jsonl)> show
[01ARZ3ND] Q: What is machine learning?
      A: Machine learning is...
[01ARY4EF] Q: Give me an example
      A: Example: image classification...

jsonl(demo.jsonl)> render
rendered: /path/to/demo_graph.svg

jsonl(demo.jsonl)> exit
```

**數據結構**：
```
root
 ↓
node_1 (What is ML?)
 ↓
node_2 (Example)
```

---

### 案例 2：分支 → 合併

**目標**：探索兩個方向，再合併

```bash
jsonl> new research
Created and opened: research.jsonl

jsonl> ask What are neural networks?
[01ARZ...] NN are...
summary: Basic NN concept

jsonl> ask How do gradients flow backward?
[01ARY...] Backprop flow: ...
summary: Backpropagation mechanism

# 切回起點，探索另一方向
jsonl> switch 01ARZ
active_node switched to 01ARZ

jsonl> ask Alternative: how about evolutionary algorithms?
[01ARW...] Evolutionary approach: ...
summary: Non-gradient optimization

# 此時圖形如：
#      root
#       ↓
#     node_1 (NN concept)
#     /    \
#   node_2  node_3
#  (backprop) (evolution)

# 合併兩條思路
jsonl> merge 01ARY,01ARW Compare gradient vs evolutionary
[01ARX...] Comparison: gradient-based is faster...
summary: Trade-offs between two approaches

jsonl> show
[01ARZ] Q: What are neural networks?
      A: NN are...
[01ARY] Q: How do gradients flow backward?
      A: Backprop flow...
[01ARW] Q: Alternative: evolutionary algorithms?
      A: Evolutionary approach...
[01ARX] Q: Compare gradient vs evolutionary
      A: Comparison: gradient-based is faster...

jsonl> exit
```

**DAG 結構**：
```
       root
        ↓
      node_1
      /    \
   node_2  node_3
     \    /
      node_4
```

**壓縮發生**：當執行 `switch 01ARZ` 時：
- 檢測到從 node_2 離開
- 自動在 node_2 下方掛一個壓縮節點（Layer 2）

---

### 案例 3：刪除與維護

**目標**：清理不良分支，優化檔案

```bash
jsonl> open research.jsonl

jsonl> status
file: research.jsonl
nodes: 5
active_node: 01ARX

jsonl> show
[01ARZ] Q: What are neural networks?
[01ARY] Q: How do gradients...
[deleted 01ARW] ...  # 決定刪除evolution分支
[01ARX] Q: Compare...

# 發現 evolution 分支不夠好，刪除
jsonl> delete 01ARW
[warn] 01ARW has a child node. It will have a broken parent reference.
deleted: 01ARW

# 此時 node_4 仍掛著 node_3 作為父親，但 node_3 是 placeholder

jsonl> maintain
maintained: compact → reorder → rebuild_index → topology written

# 結果：
# - 孤立的 placeholder node_3 被清除（因為沒子節點）
# - 檔案重新排序、索引重建

jsonl> exit
```

**前後對比**：
```
before maintain:
  node_1
  /    \
node_2 [deleted node_3]
  \    /
  node_4

after maintain:
  node_1
  ↓
node_2
  ↓
node_4 (仍掛著死亡的 node_3 作父親，但 compact 不會清除)
```

---

### 案例 4：Undo/Redo

**目標**：悔棋與復原

```bash
jsonl> ask Machine learning basics
[01ARZ...] ML basics...
summary: Overview

jsonl> ask Deep learning
[01ARY...] Deep learning extends ML...
summary: Neural net foundation

# 後悔了
jsonl> undo
undone: 01ARY (restore with `redo`)

jsonl> show
[01ARZ] Q: Machine learning basics
      A: ML basics...

# 改主意，復原
jsonl> redo
redone: 01ARY

jsonl> show
[01ARZ] Q: Machine learning basics
[01ARY] Q: Deep learning

# 新的 ask（覆蓋 redo 緩存）
jsonl> ask Reinforcement learning
[01ARW...] RL is...

# 此時 01ARY 的 undo 緩存被清空，無法再 redo
# （因為 01ARW 的出現使得舊的 redo path 廢棄）

jsonl> exit
```

**狀態轉移**：
```
初始：node_1
  ↓ ask
undo_entry=node_2, redo_entry=None
  ↓ undo
node_1（記憶體）, redo_entry=node_2
  ↓ redo
node_1 → node_2（記憶體）, undo_entry=node_2
  ↓ ask（新）
undo_entry=node_3, redo_entry=None（清空）
_flush_redo_cache() 寫 tombstone for node_2
```

---

### 案例 5：多路上下文 + Merge

**目標**：複雜的多路邏輯推理

```bash
jsonl> new ml_concepts

jsonl> ask Supervised learning basics
[n1] Supervised = labeled data...
summary: Definition and examples

jsonl> ask Classification algorithms
[n2] Classification: decision trees, SVM...
summary: Common classifiers

jsonl> switch n1
active_node switched to n1
compressed branch: c1 (1 nodes)  # 自動壓縮 n2

jsonl> ask Unsupervised learning
[n3] Unsupervised = unlabeled...
summary: Clustering and dimensionality reduction

jsonl> ask Semi-supervised learning
[n4] Semi-supervised = mix of labeled/unlabeled...
summary: Hybrid approach

# 圖現在如：
#        root
#         ↓
#        n1
#       /  \
#      n2  n3
#      ↓   ↓
#     c1  n4

# 合併 n2（分類）和 n3（非監督）的思路
jsonl> merge 01ARZ,01ARW Compare classification vs clustering
[n5] Classification focuses on labels...
     vs Clustering finds patterns...
summary: Key differences between supervised tasks

jsonl> show
[n1] Q: Supervised learning...
[n2] Q: Classification...
[n3] Q: Unsupervised...
[n4] Q: Semi-supervised...
[n5] Q: Compare classification vs clustering...

jsonl> render
rendered: ml_concepts_graph.svg

jsonl> exit
```

**最終 DAG**：
```
         root
          ↓
         n1
       /  |  \
     n2  n3  [c1: compression]
     ↓   ↓
    c1  n4
      \ /
      n5
```

---

## 第八章：擴展與未來

### 8.1 新增 ContextStrategy

假設想按時間窗口選擇上下文：

```python
class TimeWindowStrategy:
    def __init__(self, minutes: int = 60):
        self.minutes = minutes

    def collect(self, graph, active_node):
        if not active_node:
            return []

        import datetime
        now = datetime.datetime.fromisoformat(graph.nodes[active_node].created_at)
        cutoff = now - datetime.timedelta(minutes=self.minutes)

        nodes = [
            n for n in graph.nodes.values()
            if n.created_at and n.created_at >= cutoff.isoformat()
            and not n.q.startswith("[deleted")
        ]

        return sorted(nodes, key=lambda n: n.created_at)

# 使用
builder = PromptBuilder()
builder.register_strategy("time_window_60m", TimeWindowStrategy(minutes=60))
prompt = builder.build(query="...", graph=graph, strategy="time_window_60m")
```

### 8.2 自定義壓縮邏輯

```python
class KeywordExtractorCallback:
    def compress(self, nodes: list[Node]) -> CompressionResult:
        import re

        # 簡樸實作：找出所有大寫詞
        text = " ".join(n.q + " " + (n.a or "") for n in nodes)
        keywords = re.findall(r'\b[A-Z][A-Z]+\b', text)

        summary = f"explored {len(nodes)} concepts: {', '.join(set(keywords[:5]))}"
        return CompressionResult(summary=summary, keyword=list(set(keywords)))
```

### 8.3 集成 Obsidian

假設想從 Obsidian vault 直接編輯：

```python
from pathlib import Path

class ObsidianIntegration:
    def __init__(self, vault_path: str):
        self.vault = Path(vault_path)
        self.conversations_dir = self.vault / "Conversations"
        self.conversations_dir.mkdir(exist_ok=True)

    def list_conversations(self):
        return list(self.conversations_dir.glob("*.jsonl"))

    def open_conversation(self, name: str):
        path = self.conversations_dir / f"{name}.jsonl"
        if not path.exists():
            init_jsonl(path)
        return load(path)

    def save_and_render(self, graph: Graph, name: str):
        path = self.conversations_dir / f"{name}.jsonl"
        write_session(graph, path)
        svg_path = path.with_suffix(".svg")
        render_topology_svg(graph, path, svg_path)

        # 在 vault 中生成 markdown 反向鏈接
        md_path = path.with_suffix(".md")
        md_content = f"# {name}\n\n![[{svg_path.name}]]\n"
        md_path.write_text(md_content)
```

### 8.4 效能優化方向

1. **檔案索引**：使用 `topology` record 快速查詢
2. **增量加載**：只讀最後 N 條 session，延遲加載其他
3. **邊緩存**：預算 flattened_ancestors 結果
4. **並行壓縮**：多個廢棄分支同時壓縮

---

## 附錄：常見模式

### Pattern 1：新增自訂欄位

```python
# Node 加欄位
@dataclass
class Node:
    tags: list[str] = field(default_factory=list)  # 新

    def to_record(self):
        record = {...}
        if self.tags:
            record["tags"] = self.tags
        return record

# file_handler 解析
node_records[node_id] = {
    ...,
    "tags": record.get("tags", []),  # 新
}

# JSONL 示例
{"type": "node", "id": "...", "q": "...", "tags": ["important", "revisit"]}
```

### Pattern 2：會話元數據

```python
# 在 session 中存額外數據
session = {
    "type": "session",
    "session_id": "...",
    "active_node": "...",
    "metadata": {
        "user": "alice",
        "project": "ml_study",
        "tags": ["neural_networks", "backprop"]
    }
}
```

### Pattern 3：批量操作

```python
def create_conversation_tree(graph, path, tree_data):
    """
    tree_data = [
        {"q": "root q", "a": "root a", "children": [
            {"q": "child q", "a": "child a", "children": []}
        ]}
    ]
    """
    def traverse(node_id, items):
        for item in items:
            child = append_node(graph, path, item["q"], item["a"], "", parents=[node_id] if node_id else [])
            traverse(child.id, item.get("children", []))

    traverse(None, tree_data)
```

---

**完**

本文檔涵蓋了引擎的所有核心邏輯、設計決策、與實際使用。若有進一步問題，請參考各模組的 docstring 與 inline comment。
