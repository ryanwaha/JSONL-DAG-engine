# Architecture Design — JSONL DAG Conversation Engine

## 0. 文件說明

本文件記錄 JSONL DAG Conversation Engine 的架構設計決策。
它將 `core_philosophy.md` 中的設計哲學轉化為具體的技術規格與模組職責定義。

關係：`core_philosophy.md`（為什麼）→ `architecture_design.md`（怎麼做）→ 程式碼（做出來）

---

## 1. 設計哲學（摘要）

以下為 `core_philosophy.md` 中的核心原則，在此簡要列出作為後續設計決策的依據。

### 1.1 結構化資料優先
用精簡的 JSON/XML 表達拓撲邏輯，信任現代 SOTA 模型的結構化解析能力。

### 1.2 WYSIWYS（所見即所存）
歷史紀錄只儲存使用者在 UI 上真實看到的 Q-A 內容。
CoT、tool call raw JSON 等一律剝離，確保上下文乾淨。

### 1.3 黑盒化微服務
引擎內部處理圖論與壓縮邏輯，對外只暴露極簡 API，使其能無縫接入 LangGraph Agent 框架。

### 1.4 Append-only + 維護
正常操作為 append-only（避免每次完整讀寫更新的開銷），但允許週期性維護操作（重排序、清理）以提高人類可讀性。
這是 Event Sourcing + Compaction 模型。

### 1.5 Single ROOT
禁止複數無父節點。整張圖永遠只有一個 root，確保圖的連通性。

### 1.6 PKM 定位
JSONL 檔案是 Obsidian PKM 系統的一部分，階級略低於 .md 檔案。
「對話即是思考」——DAG 結構記錄的不只是結果，更是推理過程。
未來會開發 Obsidian plugin 將 JSONL 升格為第一公民。

---

## 2. 架構總覽

### 2.1 模組結構與職責

```
dag_engine.py     — DAG 核心邏輯、圖演算法、對外 API（接入口）
file_handler.py   — JSONL 讀寫、解析、維護操作
prompt_builder.py — Prompt 組裝與 Context Strategy
cli.py            — CLI 測試介面（原 main.py）
agent.py          — LLM 接口（測試用）
```

### 2.2 依賴方向（單向，無循環）

```
cli.py → dag_engine.py → file_handler.py
cli.py → prompt_builder.py → dag_engine.py（唯讀：型別與圖資料）
cli.py → agent.py
```

`agent.py` 不依賴任何本地業務模組。

### 2.3 對外 API 設計原則

`dag_engine.py` 作為黑盒引擎，對外暴露函式/類別 API，而非 CLI 互動迴圈。
外部 Agent 框架（LangGraph）直接 import 使用，不需要經過 CLI。

### 2.4 Dependency Injection

壓縮函式以 Protocol 定義介面，由呼叫方注入實作：

```python
class CompressionCallback(Protocol):
    def compress(self, nodes: list[Node]) -> CompressionResult: ...
```

- CLI 測試時：注入本地小模型呼叫
- LangGraph 整合後：orchestrator 注入統一管理的模型調用
- 引擎本身對模型提供者完全無感

---

## 3. JSONL 資料模型

### 3.1 Record Types 總表

| type | 寫入時機 | 職責 | 可有多筆？ |
|---|---|---|---|
| `meta` | init 一次 | 圖身份與 schema 資訊 | 否（唯一） |
| `node` | 每次 ask/merge | 對話節點 | 是 |
| `tombstone` | delete 時 | 軟刪除標記 | 是 |
| `session` | session 結束 | 狀態快照 + 本次敘事 | 是（每 session 一筆）|
| `topology` | 維護操作後 | 純結構 index + 圖描述 | 是（取最後一筆）|

### 3.2 meta

圖的身份資訊，init 時寫入一次，不再更動。

```json
{
  "type": "meta",
  "graph_id": "my-conversation",
  "created_at": "2026-03-07T10:00:00Z",
  "schema_version": 2,
  "node_id_scheme": "uuid4"
}
```

- `node_id_scheme`：記錄 ID 格式，方便未來遷移
- 其餘欄位可後續擴充（description, tags 等），不影響核心功能

### 3.3 node

對話節點，核心資料單元。

```json
{
  "type": "node",
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "parents": ["<parent-uuid>"],
  "q": "What is a DAG?",
  "a": "A DAG is a directed acyclic graph...",
  "sum": "Explained DAG definition and properties",
  "created_at": "2026-03-07T10:05:00Z"
}
```

**Layer 2 壓縮節點**（掛在 branch 末端的特殊 node）：

```json
{
  "type": "node",
  "id": "...",
  "parents": ["<branch-leaf-uuid>"],
  "q": "[compressed branch summary]",
  "a": null,
  "sum": "Explored BFS feasibility, abandoned due to memory constraints",
  "keyword": ["BFS", "O(V+E)", "memory limit", "abandoned"],
  "compressed": true,
  "scope": ["<uuid-1>", "<uuid-2>", "<uuid-3>"],
  "created_at": "2026-03-07T11:00:00Z"
}
```

- `compressed: true`：標記此節點為壓縮節點
- `keyword`：精確提取的關鍵字/程式碼/專有名詞（Layer 2 專用）
- `scope`：被壓縮的原始節點 UUID 列表

### 3.4 tombstone

軟刪除標記。目標節點在 `load()` 時載入為 placeholder，維持 DAG 連通性。

```json
{
  "type": "tombstone",
  "target_id": "<uuid>",
  "reason": "node_deleted",
  "deleted_at": "2026-03-07T12:00:00Z"
}
```

### 3.5 session

Session 結束時寫入。取代原有的 `checkpoint` record type。

```json
{
  "type": "session",
  "session_id": "<uuid>",
  "active_node": "<uuid>",
  "narrative": "Explored DAG basics, attempted merge, discovered design issues",
  "started_at": "2026-03-07T10:00:00Z",
  "ended_at": "2026-03-07T11:30:00Z"
}
```

- 進行中以 in-memory 為主，不寫入
- Resume 時讀取最後一筆 `session` 的 `active_node`

### 3.6 topology

維護操作後寫入的結構快照。純結構，不含 session 狀態。

```json
{
  "type": "topology",
  "edges": [
    ["uuid-abc", "uuid-def"],
    ["uuid-abc", "uuid-ghi"]
  ],
  "line_index": {
    "uuid-abc": 3,
    "uuid-def": 5,
    "uuid-ghi": 8
  },
  "roots": ["uuid-abc"],
  "updated_at": "2026-03-07T15:00:00Z"
}
```

用途：
- `line_index`：load() 快速路徑，避免 O(L) 全掃
- `edges`：圖結構的純拓樸描述，可直接用於 prompt `<topology>` 塊

### 3.7 ID 方案

- 節點 ID 使用 UUID（格式待定：UUID4 / ULID / NanoID）
- 行號（line number）僅為物理位置，維護重排後會改變
- `file_hash`（SHA256）作為 in-memory 與 file 的同步依據，獨立於 ID

### 3.8 Single ROOT 規則

- 第一次 `ask`：建立唯一 root（parents = []）
- 後續 `ask` 且 `active_node = None`：
  - 若圖無節點 → 建立 root
  - 若圖已有節點 → 錯誤：必須先 switch 到某節點
- Root 節點禁止刪除

### 3.9 刪除策略

| 節點類型 | 可刪除？ | 處理方式 |
|---|---|---|
| 葉節點（無子節點）| 自由刪除 | tombstone + placeholder |
| 中間節點（有子節點）| 允許 | tombstone + placeholder 維持連通 |
| branch 節點（2+ 子節點）| 允許，需警告 | 影響多條支線 |
| merge 節點（2+ 父節點）| 允許，需警告 | 影響脈絡合併點 |
| 唯一 root | **禁止** | 違反 Single ROOT |

刪除時 append tombstone，`load()` 遇到被刪節點時載入為 placeholder（保留 parents，q 標記為已刪除）。

### 3.10 範例 JSONL 檔案

```jsonl
{"type":"meta","graph_id":"demo","created_at":"2026-03-07T10:00:00Z","schema_version":2,"node_id_scheme":"uuid4"}
{"type":"node","id":"aaa","parents":[],"q":"What is a DAG?","a":"A DAG is...","sum":"DAG definition","created_at":"2026-03-07T10:01:00Z"}
{"type":"node","id":"bbb","parents":["aaa"],"q":"Topological sort?","a":"Topological sort is...","sum":"Topo sort explained","created_at":"2026-03-07T10:02:00Z"}
{"type":"node","id":"ccc","parents":["aaa"],"q":"BFS approach?","a":"BFS can...","sum":"BFS exploration","created_at":"2026-03-07T10:03:00Z"}
{"type":"node","id":"ddd","parents":["ccc"],"q":"[compressed branch summary]","a":null,"sum":"Explored BFS, abandoned","keyword":["BFS","abandoned"],"compressed":true,"scope":["ccc"],"created_at":"2026-03-07T10:10:00Z"}
{"type":"node","id":"eee","parents":["bbb","ccc"],"q":"Merge: combine views","a":"Combining both...","sum":"Merged topo + BFS","created_at":"2026-03-07T10:05:00Z"}
{"type":"tombstone","target_id":"ccc","reason":"node_deleted","deleted_at":"2026-03-07T10:06:00Z"}
{"type":"session","session_id":"s1","active_node":"eee","narrative":"Explored DAG basics, branched into BFS and topo sort, merged","started_at":"2026-03-07T10:00:00Z","ended_at":"2026-03-07T10:30:00Z"}
{"type":"topology","edges":[["aaa","bbb"],["aaa","ccc"],["bbb","eee"],["ccc","eee"],["ccc","ddd"]],"line_index":{"aaa":2,"bbb":3,"ccc":4,"ddd":5,"eee":6},"roots":["aaa"],"updated_at":"2026-03-07T10:30:00Z"}
```

---

## 4. 壓縮層設計

### 4.1 Layer 1 — 同步，單節點

| | |
|---|---|
| 觸發 | 每次 `ask`/`merge` 後，同步 |
| Scope | 剛產生的單一節點（Q+A）|
| Output | `sum`（語義摘要）|
| 生成者 | 主模型（同一次 structured output 呼叫）|
| 儲存 | `node.sum` 欄位 |
| Prompt 角色 | `<conversation>` 中各 turn 的 fallback 摘要；time flow 素材 |

### 4.2 Layer 2 — 異步，分支壓縮

| | |
|---|---|
| 觸發 | 離開某 branch 時（`switch`/`merge`），異步（非阻塞） |
| Scope | 該 branch 的所有節點 |
| Output | `sum`（聚合摘要）+ `keyword`（精確關鍵字/程式碼/錯誤日誌）|
| 生成者 | 本地小模型（透過 DI 注入的 CompressionCallback）|
| 儲存 | 新 node（`compressed: true`），掛在 branch 末端作為子節點 |
| Prompt 角色 | `<side_branch>` 摘要元素 |

**Progressive Enhancement**：Layer 2 未完成時，旁支摘要 fallback 至各節點的 Layer 1 `sum`。

**壓縮節點在 DAG 中的位置**：
```
主路徑: A → B → C（當前位置）
旁支:   A → D → E → [compression node]
                      ↑ compressed=true, scope=[D,E]
```

壓縮節點對外顯示為一個帶文本的單一節點。

### 4.3 Layer 3 — 時序敘事

**靜態部分**（持久化）：
| | |
|---|---|
| 觸發 | Session 結束時 |
| Scope | 本次 session 發生了什麼 |
| Output | 一段敘述文字 |
| 儲存 | `session.narrative` 欄位 |

**動態部分**（不儲存）：
| | |
|---|---|
| 觸發 | Prompt build 時即時生成 |
| Scope | 聚合所有歷史 session narrative + 當前 session 狀態 |
| Output | 完整時序敘事 |
| 儲存 | 不儲存，每次重新生成 |

Prompt 中的 `<narrative>` 組裝：

```
[2026-03-01] 開始探索 DAG 概念，建立基礎節點          ← 靜態，session record
[2026-03-05] 嘗試 merge，發現 line-as-ID 問題        ← 靜態，session record
[現在] 正在重新定義壓縮層，討論 keyword 歸屬           ← 動態，即時生成
```

累積整個圖的生命週期敘事，體現 PKM 哲學：對話過程本身值得記錄。

### 4.4 壓縮層互動關係

```
ask → Layer 1（同步，node.sum）
       ↓
switch/merge 離開 branch → Layer 2（異步，compression node）
       ↓
session 結束 → Layer 3 靜態（session.narrative）
       ↓
prompt build → Layer 3 動態（聚合 narrative + 當前狀態，不存）
```

Layer 2 未完成時不阻塞任何操作，prompt 渲染時以 Layer 1 sum 作為 fallback。

---

## 5. Prompt Schema

### 5.1 XML 標記結構

```xml
<topology>
  <node id="aaa" parents="" q="What is a DAG?" />
  <node id="bbb" parents="aaa" q="Topological sort" />
  <node id="ccc" parents="aaa" q="BFS approach" />
  <node id="eee" parents="bbb,ccc" q="Merge: combine views" />
</topology>

<conversation>
  <turn id="aaa">
    <q>What is a DAG?</q>
    <a>A DAG is a directed acyclic graph...</a>
  </turn>
  <turn id="bbb">
    <q>Topological sort?</q>
    <a>Topological sort is...</a>
    <side_branch sum="Explored BFS feasibility, abandoned due to memory constraints" keyword="BFS, O(V+E), abandoned" />
  </turn>
  <turn id="eee">
    <q>Merge: combine views</q>
    <a>Combining both approaches...</a>
  </turn>
</conversation>

<narrative>
  [2026-03-01] Explored DAG basics, established initial nodes.
  [2026-03-05] Attempted merge, discovered design issues.
  [Current] Redefining compression layers, discussing keyword placement.
</narrative>

<user_query>
  Current question goes here
</user_query>
```

- `<topology>`：拓樸地圖，讓模型理解整張圖的結構
- `<conversation>`：主路徑展平後的對話文本
- `<side_branch>`：旁支壓縮摘要（Layer 2），附著在分支點的 turn 上
- `<narrative>`：時序敘事（Layer 3 靜態 + 動態）
- `<user_query>`：當前問題

### 5.2 Context Strategy 介面

```python
class ContextStrategy(Protocol):
    def collect(self, graph: Graph, active_node: str | None) -> list[Node]: ...
```

- `MainPathStrategy`（當前預設）：active node 到 root 的單一路徑，旁支壓縮為 side_branch
- 擴充點（未來）：subtree / window / token-budget 等策略

### 5.3 prompt.md 覆寫機制

`prompt_builder.build()` 回傳 final prompt 前，覆寫專案根目錄下的 `prompt.md`。
這是內部檢查用功能，不對外暴露。

---

## 6. Session 生命週期

### 6.1 Session 開始

```
讀取最後一筆 session record
  → 有 → 取 active_node 作為起始位置
  → 無 → 掃描所有 node，取最後 appended node（fallback）
```

### 6.2 Session 進行中

所有狀態（active_node、undo cache）保持在 in-memory。
不寫 checkpoint，不寫 session record。
檔案操作只有：append node / append tombstone。

### 6.3 Session 結束

寫入一筆 `session` record，包含：
- `active_node`：當前活躍節點
- `narrative`：本次 session 的敘事摘要（Layer 3 靜態）
- `started_at` / `ended_at`

### 6.4 Crash Recovery

未正常結束 → 沒有 session record 寫入。
Recovery 策略：

1. 讀最後一筆 `session` record → 若存在，用其 `active_node`
2. 若不存在，掃描所有 node，取 `created_at` 最晚（或行號最大）的 node
3. Single ROOT 保證圖永遠連通，任何節點都能追溯到唯一 root

---

## 7. Undo/Redo

單層 undo/redo。多層回退應使用分支（branch）操作。

### 7.1 Undo

```
in-memory：標記最後一個節點為 undone
active_node：退回該節點的 parent
tombstone：暫不寫入（defer）
```

### 7.2 Redo

```
in-memory：清除 undone 標記
active_node：恢復到 undone 節點
tombstone：從未寫入，無副作用
```

### 7.3 新操作覆蓋 Redo

```
寫入 tombstone（正式捨棄 undone 節點）
清除 redo cache
繼續新操作
```

---

## 8. 維護操作

### 8.1 統一 maintain() Pipeline

所有維護操作共享同一個流程：讀取 → 轉換 → 重寫 → 更新 topology。

```python
def maintain(path: Path, operations: list[str]) -> None:
    lines, graph = load(path)
    for op in operations:
        lines, graph = OPERATIONS[op](lines, graph)
    topology = build_topology_record(graph, lines)
    lines.append(json.dumps(topology))
    rewrite(path, lines)
```

### 8.2 可用 Operations

| Operation | 功能 |
|---|---|
| `compact` | 物理移除已 tombstone 的葉節點 |
| `reorder` | 按拓樸/時序重排，提高人類可讀性 |
| `rebuild_index` | 重建 line_index（reorder 後必跑）|

### 8.3 維護後處理

- 自動寫入 `topology` record（純結構，不含 active_node）
- In-memory cache 自動失效，下次操作時重新 load

---

## 9. 已知權衡與設計決策記錄

### 9.1 Line-as-ID → UUID

原始 POC 使用行號作為 ID，簡單但脆弱——維護重排後 ID 失效。
改用 UUID，行號降為純物理位置，由 topology.line_index 橋接。

### 9.2 checkpoint → session

原始設計每次操作都 append checkpoint，導致 checkpoint 膨脹，需要 prune。
prune_checkpoints 是原地改寫，違反 append-only。
新設計：session 結束寫一次，進行中以 in-memory 為主。prune 不再需要存在。

### 9.3 keyword 放 Layer 2 而非 Layer 1

單節點上下文太少，keyword 提取容易噪音過高。
Layer 2 能看到整條 branch 的上下文，由小模型集中處理更客觀精確。
損失的顆粒度由 Layer 1 的 sum 補足。

### 9.4 壓縮節點作為 DAG 節點 vs 獨立 record type

壓縮結果作為特殊 node（`compressed: true`）掛在 branch 末端，而非獨立 record type。
好處：DAG 的圖結構自然包含壓縮結果，不需要額外的關聯邏輯。
prompt 渲染時直接作為 `<side_branch>` 的資料來源。

### 9.5 Append-only 與維護的平衡

Append-only 是「正常操作」的約束，避免每次對話都完整讀寫更新。
但不是教條——週期性維護（compact/reorder）是允許的，且有助於人類可讀性。
這區分了「即時操作」與「離線維護」兩個不同的效能場景。

### 9.6 Undo 單層設計

多層 undo 的場景（「我要回到三步前」）本質上就是分支操作。
用 `switch` 到三步前的節點，建新分支，比維護一個 undo stack 更自然、更符合 DAG 精神。
單層 undo 只處理「剛剛那一步做錯了」這個最常見的需求。

---

## 10. 未決事項

以下項目不阻塞核心實作，可在後續迭代中決定。

### 10.1 ID 格式最終選擇
UUID4（標準庫，無依賴）/ ULID（時序性）/ NanoID（短）。
需比較長度、可讀性、依賴成本。

### 10.2 Obsidian \[\[wikilinks\]\] 處理策略
儲存層 escape vs Plugin 端處理。
考量：未來可能允許對話中使用 wikilinks 作為連結。

### 10.3 Layer 3 動態部分的生成者
小模型（成本低、可本地）vs 主模型（品質高、需 API 呼叫）。

### 10.4 Context Strategy 演算法擴充
subtree / window / token-budget 等策略的具體設計。

---

## 11. 未來整合

### 11.1 LangGraph Agent 框架
`dag_engine.py` 對外暴露極簡 API，壓縮函式以 DI 注入。
LangGraph orchestrator 統一管理模型調用與任務分派。

### 11.2 RAG 向量化
`node.sum`（Layer 1）+ `keyword`（Layer 2）作為高密度 RAG 索引素材。
RAG 架構為 Matryona + BM25，非本專案核心。

### 11.3 Obsidian Plugin
將 JSONL 升格為 Obsidian 第一公民，可在 Obsidian 內檢視並修改 metadata。
提供 Dataview 等系統可解析的結構。
JSONL 內需注意避免衝突 Obsidian 語法。