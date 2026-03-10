## 當前主要目標: 整體專案重構

*設計文件*: `architecture_design.md`（已完成）
*項目排序**無絕對**先後關係*

### 架構重整
- [x] `multi_par.py` → `dag_engine.py`（DAG 核心邏輯 + 對外 API）
- [x] `multi_par.py` 拆出 `file_handler.py`（JSONL 讀寫解析）
- [x] `main.py` → `cli.py`（CLI 測試介面）
- [x] `prompt_builder.py`、`agent.py` 保留，調整 import

### JSONL 資料模型
- [x] Line-as-ID → ULID（`python-ulid`，26 字元，前 8 字元前綴供 CLI 使用）
- [x] `checkpoint` type 廢除 → 改為 `session` type（session 結束寫一次）
- [x] `tombstone` 改用 ULID 引用（`target_id` 欄位）
- [x] 新增 `topology` record type（維護後寫入，純結構 index）
- [x] 刪除 `prune_checkpoints` 功能
- [x] 實作 Single ROOT 約束（禁止多 root、禁止刪 root）
- [x] 刪除策略：branch/merge 節點刪除時加警告

### Prompt Engineering
- [x] 改用 \<xml\> 標記（conversation / narrative / user_query；topology / side_branch 待 maintenance/compression）
- [x] `prompt.md` 覆寫機制（build() 後覆寫供檢查，`PromptBuilder.prompt_dump_path`）

### 壓縮層
- [x] Layer 1：同步 sum（現有，調整欄位；Node.created_at 用於 session 邊界）
- [x] Layer 2：異步分支壓縮（compression node + keyword；LlmCompressionCallback + Stub）
- [x] Layer 3 靜態：session.narrative（session 結束時寫入；_generate_session_narrative）
- [x] Layer 3 動態：prompt build 時即時生成（不儲存；_render_time_flow Part B）
- [x] CompressionCallback Protocol（DI 介面；dag_engine.CompressionCallback）
- [x] Progressive Enhancement fallback（Layer 2 未完成時用 Layer 1 sum；_find_side_branches）
- Trade-off: scope 孤兒問題 — compact 後 compression node.scope 可能含懸空 ID，屬 metadata 不影響 DAG 連通性

### Undo/Redo
- [ ] 單層 undo（in-memory 標記 undone，defer tombstone）
- [ ] 單層 redo（清除 undone 標記）
- [ ] 新操作覆蓋 redo cache（此時寫入 tombstone）

### 維護操作
- [x] 統一 `maintain()` pipeline
- [x] compact（清理 tombstone）
- [x] reorder（拓樸/時序重排）
- [x] rebuild_index + 自動寫入 topology record

### Logging 瘦身
- [x] 移除現有 logging 系統（_setup_file_logger 等）
- [x] 只保留 prompt.md 覆寫機制

### 未決事項（不 block 實作）
- ID 格式最終選擇
- Obsidian \[\[wikilinks\]\] 衝突處理策略
- Layer 3 動態部分生成者（小模型 vs 主模型）
- Context Strategy 演算法擴充（subtree / window / token-budget）
