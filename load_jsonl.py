

import json
from pathlib import Path
from classes import Message, Meta, Thread
folder = Path("jsonls")

def load_jsonl_file(file) -> list:
    content: list[Message] = []
    for line in f:
        data = Message.model_validate_json(line)
        content.append(data)
    return content


from datetime import datetime, timezone

def utc_now() -> str:
    """Return current UTC time in ISO format."""
    return datetime.now(timezone.utc).isoformat()

res = []
for file in folder.iterdir():
    print(file.name)
    with open(file, "r", encoding='utf-8') as f:
        content = load_jsonl_file(f)
    res.append(Thread(
        meta = Meta(timestamp = utc_now()),
        content = content
    ))
    

        
            
    
    
    
    
"""
POC:直接儲存父節點 靠演算法便利
"""