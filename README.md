# JSONL DAG CLI 專案總覽

本專案是一個以 **JSONL + DAG** 為核心的互動式對話系統。它提供：
- append-only 對話資料寫入
- 多父節點（merge）
- 可追溯拓樸路徑
- 以摘要形成的時間流（meta-context）
- CLI 操作與完整檔案級 logging
- DAG 結構渲染成 SVG

> `walkthrough.md` 已移除，內容由本 README 完整取代。

---

## 1. 專案目標與設計定位

### 1.1 問題背景
一般聊天紀錄多是線性結構，不容易表示「分支討論後再合併」這種實際推理流程。此專案改用 DAG（Directed Acyclic Graph）表示對話，讓單一節點可以有多個父節點，保留脈絡重組能力。

### 1.2 核心目標
1. 對話資料可持久化且可追溯（append-only）
2. 結構可分支與合併（multi-parent）
3. 模型輸入同時包含：
- 拓樸邏輯流（Conversation History）
- 時間流摘要（Meta Context / Time Flow）
4. CLI 可完整管理會話生命週期

### 1.3 設計原則
1. **Line-as-ID**：節點 ID 使用實體行號，簡化序列化與追蹤。
2. **Append-only**：新節點與 checkpoint 皆以 append 追加。
3. **軟刪除而非硬刪除**：刪除節點後保留 placeholder，避免依賴邊斷裂。
4. **資料層 / Prompt 層 / Agent 層 / CLI 層分離**：易測試、易替換。

---

## 2. 專案架構

## 2.1 檔案結構（核心）
```text
.
├─ main.py            # CLI 入口與流程協調
├─ multi_par.py       # DAG 資料模型、解析、寫入、渲染、清理
├─ prompt_builder.py  # Prompt 策略與最終組裝
├─ agent.py           # LLM 呼叫封裝與錯誤轉譯
├─ jsonls/            # 對話資料（.jsonl）
└─ logs/              # 每個會話對應 log 檔
```

## 2.2 依賴方向（單向）
- `main.py -> multi_par.py`
- `main.py -> prompt_builder.py`
- `main.py -> agent.py`
- `prompt_builder.py -> multi_par.py`（僅型別與圖資料）
- `agent.py` 不依賴本地業務模組

這種單向依賴使得：
- 資料模型可以獨立演進
- prompt 組裝可替換策略
- agent provider 可替換（不影響 CLI）

---

## 3. JSONL 資料模型

每個會話是一個 `.jsonl` 檔案，記錄多種類型的 object：

### 3.1 record type
1. `meta`
- 檔案/圖層級 metadata
- 例：`graph_id`, `created_at`, `schema_version`

2. `checkpoint`
- 當前 active node 指標
- 可有多筆，`load()` 取「最後一筆」為有效狀態

3. `node`
- 真正對話節點
- 欄位：`parents`, `q`, `a`, `sum`

4. `tombstone`
- 軟刪除或結構整理標記
- 刪除節點時使用 `target_line` 指向被刪節點

### 3.2 Line-as-ID
- 節點 ID = 該節點在檔案中的實際行號
- `next_line_no = len(lines) + 1`
- 好處：序列化簡單、可直接人工追查

### 3.3 刪除策略（placeholder）
- `delete` 不會移除 node 行
- 會 append 一筆 tombstone：`{"type":"tombstone","target_line":N,...}`
- `load()` 遇到被刪行時，載入成 placeholder node：
- `q = "[deleted node #N]"`
- 原 `parents` 保留

這可維持 DAG 連通性與路徑可追溯性。

---

## 4. 核心演算法與複雜度

## 4.1 `load()`
- 掃描整檔，解析每行 JSON
- 收集：meta、最後 checkpoint、node records、deleted set
- 最後重建 `graph.nodes` 與 `graph.children`
- 以 tombstone 產生 placeholder node

時間複雜度：`O(L + E)`
- `L`：行數
- `E`：parent-child 邊數

## 4.2 `flattened_ancestors(line, include_self)`
- 後序 DFS（post-order）
- 先父後子，回傳拓樸順序
- 含 cycle detection（`visiting`）

時間複雜度：`O(V + E)`（以可達祖先子圖計）

## 4.3 `paths_to_root(line)`
- DFS 列舉到所有 root 的路徑
- 適合顯示多父分支

時間複雜度：與可達路徑數相關，最壞可能指數級（DAG 路徑枚舉本質）

## 4.4 `subtree(line)`
- BFS over `children`
- 去重 visited

時間複雜度：`O(V + E)`（子樹範圍）

## 4.5 merge 上下文收集
`main.py::_collect_merge_context`
- 對每個 parent 取 `flattened_ancestors(..., include_self=True)`
- 以行號去重，保持首次出現順序

用途：用多條脈絡共同生成新節點。

## 4.6 時間流（Time Flow）
`PromptBuilder` 會按 `line` 升序收集 `sum`：
- 僅保留有 summary 的節點
- 排除 deleted placeholder
- 取最後 `time_flow_max_items`（預設 24）

這提供模型「全域對話漂移」資訊，而不只局部拓樸路徑。

## 4.7 DAG 渲染
`render_topology_svg()`：
1. 先計算每個節點深度（父層最大值 + 1）
2. 依 depth 分欄、依排序分列
3. 邊以 cubic bezier 連接，節點畫矩形
4. active node 高亮

輸出 `.svg`（不依賴 graphviz 等外部工具）。

---

## 5. Prompt 組裝策略

`prompt_builder.py` 提供：
- `ContextStrategy` 介面
- `MainPathStrategy`（預設）：使用 active node 到 root 的單一路徑
- `PromptBuilder.build(...)`
- `PromptBuilder.build_from_nodes(...)`

最終 prompt 目前包含區塊：
1. `System Instructions`
2. `Conversation History`（拓樸邏輯流）
3. `Meta Context (Time Flow)`（按 append 時序摘要）
4. `User Query`

可透過註冊策略擴展更多 context 來源。

---

## 6. Agent 層

`agent.py` 封裝模型呼叫：
- 輸入：`prompt: str`
- 輸出：`AgentResponse(message, summary)`
- 使用 `with_structured_output(json_schema)` 限制輸出格式

錯誤處理：
- 缺 `GEMINI_API_KEY` -> 明確提示
- 缺 `langchain_google_genai` -> 明確提示
- DNS / `getaddrinfo failed` / errno 11001 -> 轉成可操作診斷訊息

---

## 7. CLI 功能總表

啟動：
```bash
python main.py
```

### 7.1 指令
1. `help`
- 顯示命令說明

2. `ls`
- 列出 `jsonls/*.jsonl`

3. `new <name>`
- 建立並開啟新檔（自動補 `.jsonl`）

4. `open <name>`
- 開啟既有檔案

5. `status`
- 顯示當前檔案、節點數、active node

6. `show`
- 顯示 active node 的主路徑 Q/A

7. `paths`
- 顯示 active node 到所有 root 的路徑

8. `ask <text...>`
- 用主路徑 + 時間流組 prompt，送模型
- append node + append checkpoint

9. `merge <line1,line2,...> <text...>`
- 用多父脈絡組 prompt
- 生成多父新節點 + checkpoint

10. `switch <line>`
- 切換 active node（append checkpoint）

11. `delete <line>`
- 軟刪除節點（append tombstone + placeholder）

12. `prune-checkpoints`（別名 `prune_cp`）
- 清理多餘 checkpoint，保留最後一筆

13. `render [output.svg]`
- 將圖渲染為 SVG

14. `exit` / `quit`
- 離開

---

## 8. Logging 設計

每次 `open/new` 後會啟動檔案級 logger：
- 路徑：`logs/{jsonl_stem}.log`
- 格式：`timestamp | level | message`

### 8.1 會記錄的內容
- session start
- 每次 command 與 args
- 成功操作摘要（switch / prune / render / ask / merge ...）
- 錯誤訊息
- 最終送模型的完整 prompt（ask/merge）

Prompt 會以區塊標記：
- `ask PROMPT_BEGIN`
- `...prompt...`
- `ask PROMPT_END`

`merge` 同理。

---

## 9. 常見工作流程

### 9.1 新建會話
```text
new DAG
ask What is a DAG?
ask Explain topological sort
render
```

### 9.2 分支後合併
```text
switch 5
ask branch A ...
switch 8
ask branch B ...
merge 10,12 Merge the two branches
```

### 9.3 刪除與維護
```text
delete 12
prune-checkpoints
render
```

---

## 10. 安裝與環境

## 10.1 Python
建議 Python 3.11+

## 10.2 套件
```bash
pip install pydantic python-dotenv langchain-google-genai
```

## 10.3 環境變數
`.env`：
```env
GEMINI_API_KEY=your_key_here
```

---

## 11. 錯誤診斷

1. `GEMINI_API_KEY is not set`
- 設定 `.env` 或系統環境變數

2. `Missing dependency langchain_google_genai`
- 安裝對應套件

3. `getaddrinfo failed / errno 11001`
- DNS / proxy / firewall / 網路問題

4. `line X does not exist`
- 指令指定的 node line 不存在於當前圖

---

## 12. 已知限制

1. 無檔案鎖：不適合多程序同時寫同一 jsonl
2. `prune-checkpoints` 目前是原地改寫（非 append-only）
3. line-as-ID 雖簡潔，但對人工編輯高度敏感
4. render 為內建簡易 layout，非最佳化排版引擎

---

## 13. 可擴充方向

1. 新增更多 `ContextStrategy`（例如 subtree/window/token-budget）
2. 提供 `undo`/`redo` 事件層
3. 加入檔案鎖與併發保護
4. 新增 JSON schema 驗證與離線修復工具
5. render 支援 PNG/PDF 與互動式 HTML

---

## 14. 模組速查

- CLI 協調：`main.py`
- DAG 資料層：`multi_par.py`
- Prompt 組裝：`prompt_builder.py`
- 模型 adapter：`agent.py`

這四層構成專案核心，保持了資料、推理上下文、模型呼叫與使用者介面的清晰分工。
