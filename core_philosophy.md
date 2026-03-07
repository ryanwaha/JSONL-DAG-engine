
## 核心設計哲學(部分)
1. **結構化資料優先：** 用精簡的 JSON/XML 表達拓撲邏輯，信任現代 SOTA 模型的結構化解析能力。
2. **所見即所存 (WYSIWYS - What You See Is What You Save)：** 歷史紀錄只儲存使用者在 UI 上真實看到的 Q-A 內容。將冗長的思維鏈（CoT）和工具調用 Raw JSON 剝離，確保上下文絕對乾淨，杜絕模型產生幻覺。
3. **黑盒化微服務：** 引擎內部處理所有複雜的圖論與壓縮邏輯，對外只暴露極簡 API，使其能無縫接入 LangGraph Agent 框架。

---

### 資料層 (The Data Layer - Event Sourcing)
採用 **Append-only JSONL** 格式，完美契合 DAG 的不可變性（Immutable），並支援極速的記憶體重建。

*   **唯一識別碼：** 捨棄行數（Line Index），改用 **ULID 或 NanoID**，確保系統崩潰或資料清理時圖結構不會錯位。

---

### 邏輯層與邊緣壓縮 (Logic & Edge Compression)
為解決長對話的 Token 爆炸與上下文迷失，採用 **「動態壓縮與視界展平」** 策略。

*   **主路徑展平：**
    當前對話不餵給模型整張網狀圖，而是透過反向遍歷，將從 Root 到當前節點的唯一路徑「拉直」成線性對話 將旁支節點壓縮為一單一節點附上。*禁止複數無父節點(Single ROOT)* (*此為當前的主要context strategy後續可擴充)
*   **本地小模型動態壓縮：**
    利用本地端的高效小模型（如 4B 級別），在使用者進行分支操作(branch/merge/switch...)時，對分支進行非同步壓縮。
*   **JSON 壓縮 (防呆機制)：**
    為防止小模型遺漏關鍵資訊，強制要求其壓縮輸出分為兩部分 最大化資訊密度(做為輕量化RAG素材)：
    *   `summary`: 精簡語義總結（為何做、做了什麼）。
    *   `artifacts`: **絕對精確拷貝**的程式碼、參數、錯誤日誌、關鍵字、專有名詞。


### JSONL檔案在此專案之外的角色
為PKM(obsidian)中的一部分 階級略低於md檔案「**對話即是思考**」因此才會引入DAG設計in the first place(受[[wikilinks]]的啟發) 另外也會接入RAG向量化資料庫中 而同步語意壓縮將作為資訊密度最高的快速檔(RAG有Matryona+BM25設計 非本專案重心) 另外 很顯然此**第二大腦**不需要不需要任何工具調用結果等等資訊的紀錄

之後打算額外開發一插件 將jsonl升格為obsidian第一公民 可在obsidian內檢視並修改metadata將提供給dataview等系統解析 另外jsonl內也注意避免衝突obsidian內語法 另外加入"\\"等等進行處理