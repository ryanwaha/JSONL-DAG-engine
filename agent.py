from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.tools import tool
from pydantic import BaseModel, Field
from  dotenv import load_dotenv
import random
import os
from datetime import datetime

from multi_par import *

load_dotenv()

api_key = os.getenv("GEMINI_API_KEY")
    
@tool(description="get a random float between a and b")
def get_random(a, b):
    return random.uniform(a, b)

TOOLS = [get_random]

model = ChatGoogleGenerativeAI(
    model="gemini-2.5-flash-lite",
    google_api_key=api_key 
    )

model_with_tools = model.bind_tools(TOOLS)

class response(BaseModel):
    message: str = Field(description="")
    summary: str = Field(description="summary of the message with maximum information density")

structured_model = model.with_structured_output(
    schema=response.model_json_schema(), method="json_schema"
)

def build_dag_prompt(nodes: list[Node]) -> str:
    """
    將扁平化的節點列表轉換為 LLM Prompt。
    使用 Markdown Blockquotes (>) 來表示視覺深度。
    """
    if not nodes:
        return ""

    # 1. 計算每個節點的子節點數量 (為了判斷是否為分支點)
    children_count = {}
    for node in nodes:
        for p in node.parents:
            children_count[p] = children_count.get(p, 0) + 1

    # 2. 計算視覺深度 (Visual Depth)
    # 邏輯：直系繼承不加深，分支加深，合併則視為新區塊
    node_depths = {}
    
    # 追蹤父節點是否已經被 "直系繼承" 過了
    parent_consumed = set()

    for node in nodes:
        if not node.parents:
            # 根節點：深度 0
            current_depth = 0
        elif len(node.parents) > 1:
            # 合併節點 (Merge)：通常代表彙整，視覺上我們讓它突出一點，
            # 或者可以選擇繼承 "最深" 的父節點，這裡選擇重置或設為 0 以強調它是彙整點
            current_depth = 0 
        else:
            # 單一父節點
            parent_id = node.parents[0]
            parent_depth = node_depths.get(parent_id, 0)
            
            if parent_id in parent_consumed:
                # 該父節點已經有別的子節點先繼承了 -> 這是分支 (Branch)
                current_depth = parent_depth + 1
            else:
                # 這是第一個繼承的子節點 -> 直系 (Linear)，深度不變
                current_depth = parent_depth
                parent_consumed.add(parent_id)
        
        node_depths[node.line] = current_depth

    # 3. 建構字串
    lines = []
    lines.append("### Conversation History (DAG Structure)\n")
    lines.append("Note: `>` indentation indicates branching threads.\n")

    for node in nodes:
        depth = node_depths.get(node.line, 0)
        prefix = "> " * depth
        
        # 標頭：包含 ID 和 父節點參照
        parents_str = f"Ref: {node.parents}" if node.parents else "Root"
        type_str = "MERGE" if len(node.parents) > 1 else "Node"
        
        # 組合內容
        # 如果有 summary 且該節點不是最後一個節點，可以用 summary 節省 Token
        # 這裡示範完整顯示
        lines.append(f"{prefix}[ID: {node.line}] ({type_str} <- {parents_str})")
        
        lines.append(f"{prefix}Q: {node.q}")
        if node.a:
            lines.append(f"{prefix}A: {node.a}")
        
        lines.append("\n") # 分隔線

    return "\n".join(lines)

def main():
    path = "demo.jsonl"
    graph, raw = load(path)
    active_node: int = graph.checkpoint.get("active_node") # type:ignore
    flattened = graph.flattened_ancestors(active_node, include_self=True)
    history = build_dag_prompt(flattened)
    system_instructions = "Using the context above (trace back references via ID), please answer the following...\n keep the tone concise and consistent"
    query = input("input query: ")
    final_prompt = f"{history}\n{system_instructions}\n query: {query}"
    print(final_prompt)
    stream = structured_model.stream(final_prompt)
    full = next(stream)
    for chunk in stream:
        full.update(chunk)  # type: ignore
    print(full)
    
    current_line = len(graph.nodes) + 3
    new_node = Node(
        line = current_line,
        q = query,
        a = full.get("message"), # type: ignore
        sum = full.get("summary"),# type: ignore
        parents = [active_node]
    )
    graph.nodes[current_line] = new_node
    graph.children.setdefault(active_node, [current_line])
    graph.checkpoint["active_node"] = current_line
    graph.checkpoint["updated_at"] = str(datetime.now())
    
    with open(path, "a", encoding="utf-8") as f:
        f.write(new_node.dump() + "\n" + json.dumps(graph.checkpoint) + "\n" )

    

    

        
    
"""
stream = structured_model.stream("深入超臨界二氧化碳的應用")
full = next(stream)
for chunk in stream:
    full.update(chunk)  # type: ignore

print(full)
"""

if __name__ == "__main__":
    main()