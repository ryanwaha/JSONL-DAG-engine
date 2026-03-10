from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from ulid import ULID


@dataclass
class LoadResult:
    """Structured return type from load_raw(), replacing the legacy 4-tuple."""
    meta: dict
    active_node: str | None
    node_records: dict[str, dict]
    deleted_ids: set[str]
    session_records: list[dict] = field(default_factory=list)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json_line(raw: str, lineno: int) -> dict:
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Line {lineno}: invalid JSON ({exc.msg})") from exc

    if not isinstance(record, dict):
        raise ValueError(f"Line {lineno}: JSON value must be an object")
    return record


def _parse_parents(record: dict) -> list[str]:
    raw_parents = record.get("parents")

    if raw_parents is None:
        return []

    if not isinstance(raw_parents, list):
        raise ValueError("parents must be a list")

    if any(not isinstance(p, str) for p in raw_parents):
        raise ValueError("parents must be list[str] (ULID strings)")

    return list(dict.fromkeys(raw_parents))


def _validate_checkpoint(record: dict) -> str | None:
    active_node = record.get("active_node")
    if active_node is not None and not isinstance(active_node, str):
        raise ValueError("session.active_node must be str (ULID) or null")
    return active_node


def _parse_tombstone_target(record: dict) -> str | None:
    target = record.get("target_id")
    if target is None:
        return None
    if not isinstance(target, str):
        raise ValueError("tombstone.target_id must be str (ULID)")
    return target


def _append_json_line(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def generate_id() -> str:
    """Generate a new ULID (Universally Unique Lexicographically Sortable Identifier)."""
    return str(ULID())


def init_jsonl(path: str | Path, graph_id: str | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"File already exists: {target}")

    gid = graph_id or target.stem
    meta = {
        "type": "meta",
        "graph_id": gid,
        "created_at": _utc_now(),
        "schema_version": 1,
    }
    target.write_text(
        json.dumps(meta, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def load_raw(path: str | Path) -> LoadResult:
    """Parse the JSONL file and return raw data without assembling domain objects.

    Returns a LoadResult with:
        meta            — the meta record dict
        active_node     — the last session.active_node (str or None)
        node_records    — {node_id: {"q", "a", "sum", "parents", "created_at",
                                     "compressed", "keyword", "scope"}}
        deleted_ids     — set of ULID strings targeted by tombstone records
        session_records — list of full session record dicts (history + narratives)
    """
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JSONL file does not exist: {target}")

    lines = target.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("JSONL must contain at least a meta record")

    meta: dict | None = None
    active_node: str | None = None
    node_records: dict[str, dict] = {}
    deleted_ids: set[str] = set()
    session_records: list[dict] = []

    for lineno, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue

        record = _parse_json_line(stripped, lineno)
        record_type = record.get("type")

        if record_type == "meta":
            if meta is None:
                meta = record
            continue

        if record_type == "session":
            active_node = _validate_checkpoint(record)
            session_records.append(record)  # collect full record (may contain narrative)
            continue

        if record_type == "tombstone":
            target_id = _parse_tombstone_target(record)
            if target_id is not None:
                deleted_ids.add(target_id)
            continue

        if record_type != "node":
            continue

        if "id" not in record:
            raise ValueError(f"Line {lineno}: node.id is required")
        if "q" not in record:
            raise ValueError(f"Line {lineno}: node.q is required")

        node_id = record["id"]
        node_records[node_id] = {
            "q": record["q"],
            "a": record.get("a"),
            "sum": record.get("sum"),
            "parents": _parse_parents(record),
            "created_at": record.get("created_at", ""),
            "compressed": record.get("compressed", False),
            "keyword": record.get("keyword", []),
            "scope": record.get("scope", []),
        }

    if meta is None:
        raise ValueError("JSONL missing meta record")

    return LoadResult(
        meta=meta,
        active_node=active_node,
        node_records=node_records,
        deleted_ids=deleted_ids,
        session_records=session_records,
    )


def append_raw(path: Path, record: dict) -> None:
    """Append a single JSON record to the JSONL file."""
    _append_json_line(path, record)


def rewrite(path: Path, lines: list[str]) -> None:
    """Overwrite the JSONL file with the given lines (maintenance use only)."""
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")