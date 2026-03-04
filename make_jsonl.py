"""
makes jsonl files from Google AI Studio history
"""

import json
from uuid import uuid4
from time import time
import os

from classes import Message
    
os.mkdir("jsonls")
    
dir = "raw_json/"
paths = ["12th Century Marriage & Facts.json", "Blackboards Are Usually.json", "Starfish Are Disembodied Heads.json"]

for path in paths:
    print(f"processing {path}")
    with open(dir + path, "r", encoding='utf-8') as f:
        data = json.load(f)
        content: list[Message] = []
        temp = ''
        for chunk in data['chunkedPrompt']['chunks']:
            text: str = chunk.get('text')
            role: str = chunk.get('role')
            if role == 'user':
                temp = text
                continue
            elif role == 'model' and not chunk.get('isThought', False):
                continue
            content.append(Message(
                parent = [],
                uid = str(uuid4()).strip()[:8],
                role = role,
                q = temp,# type: ignore
                a = text
                ))
    new_path = f"jsonls/t_{path.strip()[:10]}.jsonl" 
    with open(new_path, "w", encoding="utf-8") as f:
        print(f"writing {path}")
        for msg in content:
            f.write(msg.model_dump_json() + "\n")
                 
            