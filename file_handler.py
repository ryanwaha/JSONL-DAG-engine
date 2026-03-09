from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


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


def _parse_parents(record: dict, lineno: int) -> list[int]:
    raw_parents = record.get("parents")

    if raw_parents is None:
        legacy_parent = record.get("parent")
        parents = [] if legacy_parent is None else [legacy_parent]
    else:
        if not isinstance(raw_parents, list):
            raise ValueError(f"Line {lineno}: parents must be a list")
        parents = raw_parents

    if any((not isinstance(p, int)) or isinstance(p, bool) for p in parents):
        raise ValueError(f"Line {lineno}: parents must be list[int]")

    parents = list(dict.fromkeys(parents))

    if lineno in parents:
        raise ValueError(f"Line {lineno}: node cannot be its own parent")

    return parents


def _validate_checkpoint(record: dict, lineno: int) -> dict:
    active_node = record.get("active_node")
    if active_node is not None and ((not isinstance(active_node, int)) or isinstance(active_node, bool)):
        raise ValueError(f"Line {lineno}: checkpoint.active_node must be int or null")
    return record


def _parse_tombstone_target(record: dict, lineno: int) -> int | None:
    target = record.get("target_line")
    if target is None:
        return None
    if (not isinstance(target, int)) or isinstance(target, bool):
        raise ValueError(f"Line {lineno}: tombstone.target_line must be int")
    if target <= 0:
        raise ValueError(f"Line {lineno}: tombstone.target_line must be positive")
    return target


def _append_json_line(path: Path, record: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def next_line_no(raw_lines: list[str]) -> int:
    return len(raw_lines) + 1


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
    checkpoint = {
        "type": "checkpoint",
        "active_node": None,
        "updated_at": _utc_now(),
    }
    target.write_text(
        json.dumps(meta, ensure_ascii=False) + "\n" + json.dumps(checkpoint, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def load_raw(
    path: str | Path,
) -> tuple[dict, dict, dict[int, dict], set[int], list[str]]:
    """Parse the JSONL file and return raw data without assembling domain objects.

    Returns:
        (meta, checkpoint, node_records, deleted_lines, raw_lines)

        meta          — the meta record dict
        checkpoint    — the last checkpoint record dict
        node_records  — {lineno: {"q": ..., "a": ..., "sum": ..., "parents": [...]}}
        deleted_lines — set of line numbers targeted by tombstone records
        raw_lines     — the original text lines (used for line-number counting)
    """
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JSONL file does not exist: {target}")

    lines = target.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError("JSONL must contain at least a meta record")

    meta: dict | None = None
    checkpoint: dict | None = None
    node_records: dict[int, dict] = {}
    deleted_lines: set[int] = set()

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

        if record_type == "checkpoint":
            checkpoint = _validate_checkpoint(record, lineno)
            continue

        if record_type == "tombstone":
            target_line = _parse_tombstone_target(record, lineno)
            if target_line is not None:
                deleted_lines.add(target_line)
            continue

        if record_type != "node":
            continue

        if "q" not in record:
            raise ValueError(f"Line {lineno}: node.q is required")

        node_records[lineno] = {
            "q": record["q"],
            "a": record.get("a"),
            "sum": record.get("sum"),
            "parents": _parse_parents(record, lineno),
        }

    if meta is None:
        raise ValueError("JSONL missing meta record")

    if checkpoint is None:
        checkpoint = {
            "type": "checkpoint",
            "active_node": None,
            "updated_at": _utc_now(),
        }

    return meta, checkpoint, node_records, deleted_lines, lines


def append_raw(path: Path, record: dict) -> None:
    """Append a single JSON record to the JSONL file."""
    _append_json_line(path, record)


def prune_redundant_checkpoints(path: str | Path) -> dict:
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JSONL file does not exist: {target}")

    lines = target.read_text(encoding="utf-8").splitlines()
    checkpoint_indexes: list[int] = []

    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped:
            continue
        record = _parse_json_line(stripped, idx + 1)
        if record.get("type") == "checkpoint":
            checkpoint_indexes.append(idx)

    if len(checkpoint_indexes) <= 1:
        return {
            "removed": 0,
            "kept_line": (checkpoint_indexes[0] + 1) if checkpoint_indexes else None,
        }

    keep_idx = checkpoint_indexes[-1]
    removed = 0

    for idx in checkpoint_indexes[:-1]:
        tombstone = {
            "type": "tombstone",
            "reason": "ckpt",
        }
        lines[idx] = json.dumps(tombstone, ensure_ascii=False)
        removed += 1

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "removed": removed,
        "kept_line": keep_idx + 1,
    }