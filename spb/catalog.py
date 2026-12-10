"""Append-only task catalog and screening log, stored as git JSON Lines.

The catalog is the source of truth of *what was captured*: one immutable record
per runtime task.  It is deliberately simple: no revisions, no lifecycle state
machine, no migration layer.  Releasing packages and retiring tasks are
properties of a separate release manifest, so history is never rewritten.
"""

from __future__ import annotations

import json
from pathlib import Path

from .canonical import ContractError, require, sha256_hex, stamp

TASK_ID_RE = __import__("re").compile(r"spb-[0-9a-f]{12}")
CATALOG_SCHEMA = "1.0"
SCREEN_SCHEMA = "1.0"
CATALOG_FILE = Path("catalog/tasks.jsonl")
SCREEN_FILE = Path("catalog/screens.jsonl")


def task_id_for(issue, kernel_commit):
    return "spb-" + sha256_hex(f"{issue}|{kernel_commit}".encode("ascii"))[:12]


def validate_task_record(record):
    require(isinstance(record, dict), "task record must be an object")
    expected = {
        "schema_version", "task_id", "issue", "feed_status", "arch",
        "kernel_commit", "crash_class", "crash_title", "target",
        "priority", "assets", "texts", "syzbot", "captured_at",
    }
    require(set(record) == expected,
            f"unexpected task record fields: {sorted(set(record) ^ expected)}")
    require(record["schema_version"] == CATALOG_SCHEMA, "unknown catalog schema")
    require(TASK_ID_RE.fullmatch(record["task_id"]) is not None, "invalid task id")
    require(isinstance(record["issue"], str) and record["issue"], "invalid issue")
    require(record["feed_status"] in ("open", "fixed"), "invalid feed status")
    require(record["arch"] == "x86_64", "only x86_64 runtime tasks are supported")
    stamp(record["captured_at"])
    for key in ("crash_class", "crash_title"):
        require(isinstance(record[key], str) and record[key], f"invalid {key}")
    require(isinstance(record["target"], dict)
            and isinstance(record["target"].get("required"), list)
            and record["target"]["required"], "invalid target signature")
    require(isinstance(record["priority"], dict)
            and type(record["priority"].get("score")) is int,
            "invalid priority")
    require(isinstance(record["assets"], dict)
            and "kernel" in record["assets"] and "disk" in record["assets"],
            "runtime task needs kernel and disk assets")
    for role, asset in record["assets"].items():
        require(isinstance(asset, dict), f"invalid asset {role}")
        for field in ("repo", "path", "sha256", "size", "md5", "compression",
                      "source_url"):
            require(field in asset, f"asset {role} is missing {field}")
        require(isinstance(asset["sha256"], str) and len(asset["sha256"]) == 64,
                f"invalid sha256 for {role}")
        require(type(asset["size"]) is int and asset["size"] > 0,
                f"invalid size for {role}")
    require(isinstance(record["texts"], dict), "invalid texts")
    for role in ("report", "config", "repro"):
        entry = record["texts"].get(role)
        require(isinstance(entry, dict), f"invalid texts.{role}")
        require(isinstance(entry.get("path"), str) and entry["path"],
                f"invalid texts.{role}.path")
        require(isinstance(entry.get("sha256"), str)
                and len(entry["sha256"]) == 64,
                f"invalid texts.{role}.sha256")
        require(type(entry.get("size")) is int and entry["size"] > 0,
                f"invalid texts.{role}.size")
    return record


def validate_screen_record(record):
    require(isinstance(record, dict), "screen record must be an object")
    require(record.get("schema_version") == SCREEN_SCHEMA, "unknown screen schema")
    require(isinstance(record.get("issue"), str) and record["issue"], "invalid issue")
    require(isinstance(record.get("status"), str) and record["status"], "invalid status")
    require(isinstance(record.get("reason"), str), "invalid reason")
    return record


def read_jsonl(path, validate):
    path = Path(path)
    if not path.is_file():
        return []
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ContractError(f"{path}:{number}: invalid JSON: {exc}") from exc
        records.append(validate(record))
    return records


def append_jsonl(path, records):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        stream.flush()
    return len(records)


def load_catalog(path=CATALOG_FILE):
    tasks = {}
    for record in read_jsonl(path, validate_task_record):
        require(record["task_id"] not in tasks,
                f"duplicate task id in catalog: {record['task_id']}")
        tasks[record["task_id"]] = record
    return tasks


def load_screens(path=SCREEN_FILE):
    latest = {}
    for record in read_jsonl(path, validate_screen_record):
        latest[record["issue"]] = record
    return latest


def append_task(record, path=CATALOG_FILE):
    validate_task_record(record)
    append_jsonl(path, [record])


def append_screens(records, path=SCREEN_FILE):
    for record in records:
        validate_screen_record(record)
    if records:
        append_jsonl(path, records)


def catalog_digest(tasks):
    lines = [json.dumps(task, sort_keys=True, separators=(",", ":"))
             for _, task in sorted(tasks.items())]
    return sha256_hex(("\n".join(lines) + "\n").encode("utf-8"))


__all__ = [
    "CATALOG_FILE", "SCREEN_FILE", "TASK_ID_RE",
    "append_screens", "append_task", "catalog_digest", "load_catalog",
    "load_screens", "task_id_for", "validate_screen_record",
    "validate_task_record",
]
