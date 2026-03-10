# JSONL + DAG 對話引擎

**個人知識管理（PKM）的對話推理系統**。用 DAG 捕捉對話的分支、合併、探索過程，而非線性 chat history。

- 🧠 **多父節點（merge）**：在分歧點合並多條思路
- 📝 **Append-only 儲存**：對話履歷完整可追溯
- 🔗 **軟刪除**：刪除節點保留連通性
- 🎯 **三層壓縮**：同步 sum + 異步分支總結 + 會話敘述
- 🌐 **Ollama/Gemini 雙後端**：本地或雲端 LLM
- 📊 **SVG 拓樸渲染**：視覺化整個對話結構

---

## ⚡ 5 分鐘快速開始

### 安裝

```bash
# Python 3.11+ 必需
pip install pydantic python-dotenv langchain-google-genai python-ulid
```

### 配置（二選一）

**選項 A：使用 Gemini**
```bash
# .env
GEMINI_API_KEY=your_api_key_here
```

**選項 B：使用 Ollama（本地）**
```bash
# 先起 Ollama：ollama serve
# .env
LLM_BACKEND=ollama
OLLAMA_MODEL=qwen3.5-2b
OLLAMA_BASE_URL=http://localhost:11434/v1
```

### 運行

```bash
python main.py
```

### 3 個命令示範

```
jsonl> new my_chat
Created and opened: my_chat.jsonl

jsonl(my_chat.jsonl)> ask What is a DAG?
[01ARZ3NDEKTSV4RRFFQ69G5FAV] A Directed Acyclic Graph is...
summary: DAG = nodes + directed edges, no cycles

jsonl(my_chat.jsonl)> render
rendered: /path/to/my_chat_graph.svg

jsonl(my_chat.jsonl)> exit
```

---

## 🧭 核心概念（3 分鐘）

### 為什麼是 DAG？

傳統聊天 = 線性對話鏈：`Q1 → A1 → Q2 → A2 → ...`

實際推理 = 有分支與合併：
- 探索 A 方向 → 死胡同 → 回到岔路
- 同時在 B 方向實驗 → 發現新想法
- 合併兩條思路 → 得出結論

**DAG 自然表示這種流程**，每個節點可有多個父節點。

### 四個關鍵數據概念

| 概念 | 說明 |
|------|------|
| **ULID** | 26 字元全局唯一 ID（前 8 字元可作 CLI 前綴） |
| **Node** | Q-A 對 + 父節點列表 + 摘要 + 關鍵詞 |
| **Session** | 一次執行期，紀錄 active_node 與選填敘述 |
| **Tombstone** | 軟刪除標記，目標節點變成 placeholder |

### 三層壓縮

```
┌─ Layer 1: 同步 sum
│  每個 node 有一行摘要（ask 時模型生成）
│
├─ Layer 2: 異步分支壓縮
│  switch 時：如果離開某分支，自動生成該分支的「壓縮節點」
│  保留分支摘要 + 關鍵詞，掛在分支葉子下
│
└─ Layer 3: 會話敘述
   exit 時：用本次 session 的摘要生成一行敘述
   存入 session.narrative
```

### Append-only 與軟刪除

```jsonl
{"type": "meta", ...}                    # 檔案初始化
{"type": "node", "id": "01ARZ", ...}     # 新增對話
{"type": "node", "id": "01ARY", ...}
{"type": "tombstone", "target_id": "01ARY"}  # 刪除 01ARY
```

讀檔時，`load_raw()` 會將被 tombstone 標記的節點轉成 placeholder，保留連接但隱藏內容。

---

## 🎮 CLI 命令速查

### 檔案與會話

| 命令 | 效果 |
|------|------|
| `ls` | 列出 `jsonls/` 中所有 .jsonl 檔 |
| `new <name>` | 建立並開啟新對話檔（自動補 `.jsonl`） |
| `open <name>` | 開啟既有檔 |
| `status` | 顯示當前檔名、節點數、active_node |
| `exit` / `quit` | 儲存 session 並離開 |

### 導航與查看

| 命令 | 效果 |
|------|------|
| `show` | 顯示 active_node 的主路徑（Q/A） |
| `paths` | 顯示 active_node 到所有 root 的所有路徑 |
| `switch <id>` | 將 active_node 移至 `<id>`（8 字元 ULID 前綴） |
| `render [output.svg]` | 渲染 DAG 為 SVG（默認 `{filename}_graph.svg`） |

### 對話與編輯

| 命令 | 效果 |
|------|------|
| `ask <text...>` | 用主路徑 + 時間流組 prompt，追加新節點 |
| `merge <id1,id2,...> <text...>` | 從多個父節點合併，生成新節點 |
| `delete <id>` | 軟刪除節點（保留 placeholder 維持連接） |
| `undo` | 撤銷上一次 ask/merge（單層，in-memory） |
| `redo` | 復原上一次 undo |

### 維護

| 命令 | 效果 |
|------|------|
| `maintain` | 執行維護管道：compact → reorder → rebuild_index |
| `help` | 顯示所有命令 |

---

## 📚 常見工作流

### 工作流 1：單線探索 → 渲染

```
new research
ask What are transformers?
ask How do attention mechanisms work?
ask Explain self-attention step by step
render
show
exit
```

**結果**：三個節點的線性鏈 → SVG 圖形化 → 主路徑文本

---

### 工作流 2：分支探索 → 合併

```
new ml_concepts

ask What is gradient descent?
# 現在 active_node = node_1

ask Applications in neural networks
# active_node = node_2（node_1 的子節點）

switch 01ARZ3ND   # 切回 node_1
ask Alternative optimization methods (Adam, RMSprop)
# active_node = node_3（也是 node_1 的子節點）

# 此時樹如下：
#     node_1 (gradient descent)
#    /      \
#  node_2  node_3
# 如果切離 node_2，它會自動被壓縮

merge 01ARY5NE,01ARZ3ND Compare the two approaches
# active_node = node_4（node_2, node_3 的共同子節點）

render
exit
```

**結果**：一個簡單的合併 DAG，並自動壓縮廢棄分支

---

### 工作流 3：刪除與維護

```
open research.jsonl

show
# [01ARZ] Q: ...
#      A: ...

delete 01ARZ    # 軟刪除
# 若 01ARZ 是 active_node，自動退回其第一個父節點

show
# [01ARY] Q: ...（退回到 01ARZ 的父節點）

maintain
# compact（清理孤立 tombstone 葉子）
# reorder（拓樸排序）
# rebuild_index（重建 topology record）

exit
```

---

## 🏗️ 架構總覽

```
┌────────────────────────────────────┐
│         cli.py                     │ ← 使用者介面（REPL）
│  CliState, command handlers        │
└────────┬─────────────────────────┬─┘
         │                         │
    ┌────▼──────────────┐    ┌────▼─────────────────┐
    │   dag_engine.py   │    │  prompt_builder.py   │
    │ ─────────────────  │    │ ─────────────────────│
    │ Graph, Node       │    │ ContextStrategy      │
    │ append_node       │    │ build()              │
    │ switch_active     │    │ _render_conversation │
    │ delete_node       │    │ _render_time_flow    │
    │ maintain()        │    │                      │
    │ detect_abandoned_ │    │                      │
    │  branch()         │    │                      │
    └────┬──────────────┘    └────┬─────────────────┘
         │                         │
    ┌────▼──────────────────────────▼─────┐
    │      file_handler.py               │
    │ ─────────────────────────────────  │
    │ load_raw() ← JSONL 解析            │
    │ append_raw() ← append 單筆 record  │
    │ rewrite() ← 全檔重寫（maintain）   │
    │ generate_id() ← 產生 ULID         │
    └────────┬──────────────────────────┘
             │
    ┌────────▼──────────────┐
    │   jsonls/*.jsonl       │
    │  (append-only 檔案)    │
    └───────────────────────┘

         ┌─────────────────────┐
         │    agent.py         │
         │ ─────────────────── │
         │ generate()          │
         │ generate_compression│
         │ (Ollama/Gemini)     │
         └─────────────────────┘
```

### 依賴方向（單向）

```
cli.py  → dag_engine.py
        → prompt_builder.py
        → agent.py

prompt_builder.py → dag_engine.py（僅型別 + 圖資料）

file_handler.py ← dag_engine.py（re-export init_jsonl, generate_id）

agent.py（無本地依賴）
```

這種設計讓：
- 資料層（file_handler）獨立演進
- DAG 邏輯（dag_engine）可單獨測試
- Prompt 策略可替換（ContextStrategy）
- LLM 後端可替換（agent.py）

---

## 📡 給外部系統的 API

若要從 Python 應用或 Obsidian 外掛呼叫此引擎，這是公開 API：

### 核心函數

```python
from dag_engine import (
    Graph, Node, CompressionResult, CompressionCallback,
    load, append_node, switch_active, delete_node,
    write_session, maintain, render_topology_svg,
    init_jsonl, generate_id
)

# 初始化
init_jsonl("path/to/chat.jsonl", graph_id="my_graph")

# 載入
graph: Graph = load("path/to/chat.jsonl")

# 新增節點
node = append_node(
    graph,
    Path("path/to/chat.jsonl"),
    q="What is X?",
    a="X is...",
    sum_text="brief summary",
    parents=[]  # 或 [existing_node_id]
)

# 切換活躍節點（自動壓縮廢棄分支）
compression_node = switch_active(
    graph,
    Path("path/to/chat.jsonl"),
    target_id=node.id,
    compression_callback=MyCompressionCallback()
)

# 軟刪除
delete_node(graph, Path(...), target_id)

# 儲存會話
write_session(graph, Path(...), narrative="session summary")

# 維護
maintain(Path(...))

# 渲染
render_topology_svg(graph, Path(...), output_path="graph.svg")
```

### 自定義壓縮回調

實作 `CompressionCallback` Protocol：

```python
from dag_engine import CompressionCallback, CompressionResult, Node
from agent import generate_compression

class MyCompressionCallback:
    def compress(self, nodes: list[Node]) -> CompressionResult:
        text = "\n".join(f"Q: {n.q}\nA: {n.a}" for n in nodes if n.a)
        prompt = "Summarize this branch: " + text
        resp = generate_compression(prompt)
        return CompressionResult(summary=resp.summary, keyword=resp.keyword)

# 傳給 switch_active
switch_active(graph, path, target_id, MyCompressionCallback())
```

---

## 🔧 環境變數

### Gemini 後端（預設）

```env
LLM_BACKEND=gemini
GEMINI_API_KEY=sk-...
```

### Ollama 後端

```env
LLM_BACKEND=ollama
OLLAMA_MODEL=qwen3.5-2b
OLLAMA_BASE_URL=http://localhost:11434/v1
```

### Prompt 檔案

```env
PROMPT_DUMP_PATH=prompt.md  # build() 後會覆寫此檔供檢視
```

---

## 🐛 常見問題與診斷

### Q: 啟動時報 `GEMINI_API_KEY is not set`

**A**: 設定環境變數或 `.env`
```bash
export GEMINI_API_KEY=your_key
# 或
echo "GEMINI_API_KEY=your_key" > .env
```

### Q: Ollama 連不上

**A**: 確認 Ollama 服務已起
```bash
ollama serve        # 終端 1
python main.py      # 終端 2
```

### Q: `Field required [type=missing]` 錯誤

**A**: 小模型（如 qwen3.5-2b）有時不遵守 JSON schema。此時改用 prompt 注入而非 structured output，已內建在 `agent.py`。

### Q: 多進程同時編輯同一 JSONL

**A**: 暫無檔案鎖，不支持並行寫入。建議單一進程或外部加鎖。

### Q: `switch` 後為什麼自動壓縮了？

**A**: 這是 Layer 2 壓縮：當離開某分支時，自動生成分支摘要以節省 token。詳見 `dag_engine.switch_active()` 與 `detect_abandoned_branch()`。

---

## 📖 深入理解

- **walkthrough.md** — 8 章詳細講解，涵蓋設計決策、算法、實戰案例
- **CLAUDE.md** — 開發指導與架構目標
- **TODO.md** — 已完成的重構項目與未決事項

---

## 🚀 可能的擴展

1. **更多 ContextStrategy** — subtree / sliding-window / token-budget aware
2. **Obsidian 外掛** — 在 vault 內直接編輯對話 DAG
3. **HTTP API** — Flask/FastAPI 包裝，供外部應用調用
4. **併發與檔案鎖** — 支持多使用者同步編輯
5. **交互式渲染** — HTML 圖表，可點擊展開節點

---

## 📋 模組速查

| 模組 | 職責 |
|------|------|
| `cli.py` | REPL 主迴圈、命令分派、使用者互動 |
| `dag_engine.py` | DAG 核心邏輯、圖操作、演算法 |
| `file_handler.py` | JSONL 解析、序列化、檔案 I/O |
| `prompt_builder.py` | Prompt 組裝、ContextStrategy 管理 |
| `agent.py` | LLM 呼叫、結構化輸出、錯誤轉譯 |
| `main.py` | 入口 shim（3 行） |

---

## 📄 授權與貢獻

本專案為個人 PKM 工具，架構與決策文檔詳見 `architecture_design.md`。
