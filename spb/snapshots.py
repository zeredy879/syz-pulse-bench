"""Immutable dataset snapshots shared by GitHub, Hugging Face and Harbor Hub.

A snapshot is keyed by the content-addressed release id.  It records the exact
task membership, package digests, archive digests and verifier revision so an
evaluation can name one immutable dataset version instead of "whatever the
rolling feed contains today".
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

from .canonical import ContractError, canonical_text, require, sha256_hex, utc
from .catalog import load_catalog

SNAPSHOT_SCHEMA = "1.0"
REFERENCE_SCHEMA = "1.0"
SNAPSHOT_DIR = Path("catalog/snapshots")
REFERENCE_FILE = Path("catalog/reference-snapshot.json")
TEMPLATE_ROOT = Path(__file__).resolve().parents[1] / "templates"
VERIFIER_FILES = (
    "task.toml.tmpl",
    "instruction.md",
    "tests/poc_runner.py",
    "tests/test.sh",
    "tests/Dockerfile",
    "tests/fetch_assets.py",
    "environment/Dockerfile",
    "environment/fetch_assets.py",
    "environment/run_poc.py",
)


def verifier_revision():
    """Hash the generic verifier/task templates that affect grading."""
    digest = hashlib.sha256()
    for relative in VERIFIER_FILES:
        path = TEMPLATE_ROOT / relative
        require(path.is_file(), f"missing verifier template: {relative}")
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _artifact_digests(record):
    assets = {role: value["sha256"]
              for role, value in sorted(record["assets"].items())}
    texts = {role: value["sha256"]
             for role, value in sorted(record["texts"].items())}
    return {"assets": assets, "texts": texts}


def snapshot_document(config, release, tasks, dataset_content_hash,
                      harbor_state, *, catalog_path="catalog/tasks.jsonl",
                      created_at=None):
    """Build the immutable snapshot payload.

    ``tasks`` is a mapping task_id -> {harbor_name, harbor_digest,
    package_sha256}.  The catalog supplies artifact and verifier provenance.
    """
    release_id = release["release_id"]
    catalog = load_catalog(catalog_path)
    rows = []
    for task_id in sorted(tasks):
        require(task_id in catalog, f"snapshot task is not in the catalog: {task_id}")
        info = tasks[task_id]
        rows.append({
            "task_id": task_id,
            "harbor_name": info["harbor_name"],
            "harbor_digest": info["harbor_digest"],
            "package_sha256": info["package_sha256"],
            "artifacts": _artifact_digests(catalog[task_id]),
        })
    document = {
        "schema_version": SNAPSHOT_SCHEMA,
        "snapshot_id": f"spb-{release_id}",
        "release_id": release_id,
        "dataset_name": config.harbor.dataset,
        "dataset_content_hash": dataset_content_hash,
        "task_count": len(rows),
        "tasks": rows,
        "verifier_revision": verifier_revision(),
        "created_at": created_at or utc(dt.datetime.now(dt.timezone.utc).isoformat()),
        "harbor": {
            "dataset": config.harbor.dataset,
            "status": harbor_state.get("status", "pending"),
            "tags": list(harbor_state.get("tags") or []),
            "revision": harbor_state.get("revision"),
            "content_hash": harbor_state.get("dataset_content_hash"),
            "published_at": harbor_state.get("published_at"),
        },
    }
    return document


def write_snapshot(document, directory=SNAPSHOT_DIR):
    """Write a snapshot once; an existing file must be byte-identical."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(document, sort_keys=True, indent=1) + "\n").encode("utf-8")
    path = directory / f"{document['release_id']}.json"
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if canonical_text(existing) != canonical_text(document):
            raise ContractError(
                f"snapshot {path} already exists with different content; "
                "snapshots are immutable")
        return path, False
    path.write_bytes(payload)
    return path, True


def complete_publication(path, harbor):
    """Fill Harbor publication metadata once, before the snapshot leaves pending.

    Task membership and all content digests are immutable.  The only permitted
    edit is recording the API-confirmed Harbor revision/tag after a pending
    publication.  A snapshot that is already synced is never rewritten.
    """
    path = Path(path)
    require(path.is_file(), f"snapshot not found: {path}")
    document = json.loads(path.read_text(encoding="utf-8"))
    require(document.get("schema_version") == SNAPSHOT_SCHEMA,
            "unknown snapshot schema")
    current = document.get("harbor") or {}
    require(current.get("status") == "pending",
            "only a pending snapshot may record its first Harbor publication")
    updated = dict(document)
    updated["harbor"] = {
        "dataset": harbor.get("dataset") or current.get("dataset"),
        "status": "synced",
        "tags": list(harbor.get("tags") or current.get("tags") or []),
        "revision": harbor.get("revision"),
        "content_hash": harbor.get("dataset_content_hash") or harbor.get("content_hash"),
        "published_at": harbor.get("published_at"),
    }
    path.write_text(json.dumps(updated, sort_keys=True, indent=1) + "\n",
                    encoding="utf-8")
    return updated


def reference_document(document):
    return {
        "schema_version": REFERENCE_SCHEMA,
        "snapshot_id": document["snapshot_id"],
        "release_id": document["release_id"],
        "dataset_name": document["dataset_name"],
        "harbor_dataset": document["harbor"]["dataset"],
        "task_count": document["task_count"],
        "created_at": document["created_at"],
        "snapshot_path": f"catalog/snapshots/{document['release_id']}.json",
    }


def write_reference(document, path=REFERENCE_FILE, *, reason="reference snapshot"):
    path = Path(path)
    payload = reference_document(document)
    payload["reason"] = reason
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n",
                    encoding="utf-8")
    return payload


def set_reference(release_id, *, snapshot_dir=SNAPSHOT_DIR,
                  path=REFERENCE_FILE, reason="manual reference"):
    snapshot_path = Path(snapshot_dir) / f"{release_id}.json"
    require(snapshot_path.is_file(), f"snapshot not found: {snapshot_path}")
    document = json.loads(snapshot_path.read_text(encoding="utf-8"))
    require(document.get("release_id") == release_id, "snapshot release id mismatch")
    return write_reference(document, path, reason=reason)


def load_reference(path=REFERENCE_FILE):
    path = Path(path)
    require(path.is_file(), f"reference snapshot not found: {path}")
    document = json.loads(path.read_text(encoding="utf-8"))
    require(document.get("schema_version") == REFERENCE_SCHEMA,
            "unknown reference snapshot schema")
    return document


__all__ = ["REFERENCE_FILE", "SNAPSHOT_DIR", "complete_publication",
           "load_reference", "reference_document", "set_reference",
           "snapshot_document", "verifier_revision", "write_reference",
           "write_snapshot"]
