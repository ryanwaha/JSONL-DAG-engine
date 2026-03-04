
import json
import os
from pydantic import BaseModel
from dataclasses import dataclass

from datetime import datetime, timezone

def utc_now() -> str:
    """Return current UTC time in ISO format."""
    return datetime.now(timezone.utc).isoformat()

class Message(BaseModel):
    parent: list[Message] | None
    uid: str | None
    role: str | None
    q: str
    a: str
    #token_count: int


class mlite(BaseModel):
    q: str
    a: str
        
    
class Meta(BaseModel):
    timestamp: str
    #name: str
    #parent: list | None
    #child: list | None    

class Thread(BaseModel):
    meta: Meta
    content: list[Message]
    
    

