"""Release: turn captured runtime records into rollout-ready Harbor packages.

Release never talks to syzbot.  It consumes the catalog and the archived
materials, renders one generic Harbor task per record, uploads changed packages
to the bench dataset, and writes a release manifest that selects the currently
active task set.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import tempfile
from pathlib import Path

from .canonical import ContractError, canonical_text, require, sha256_hex, utc
from .catalog import load_catalog
from .harbor import build_package
from . import hfstore


def _load_release(path):
    path = Path(path)
    if not path.is_file():
        return {"schema_version": "1.0", "tasks": {}}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContractError(f"invalid release manifest: {exc}") from exc
    require(document.get("schema_version") == "1.0", "unknown release schema")
    require(isinstance(document.get("tasks"), dict), "release tasks must be a mapping")
    return document


def _bench_readme(tasks, retired, release_id):
    lines = [
        "# Syz Pulse Bench", "",
        "Evaluation-only distribution of runtime PoC tasks. Each task boots the",
        "exact archived syzbot kernel build; the verifier is generic and scores",
        "1 only when the submitted PoC reproduces the recorded crash signature.",
        "", f"Release `{release_id}` · {len(tasks)} active task(s)", "",
        "| task | package |", "| --- | --- |",
    ]
    for task_id in sorted(tasks):
        lines.append(f"| `{task_id}` | `{tasks[task_id]['package']}` |")
    lines.extend(["", "Kernel/disk bytes are stored in the companion artifacts dataset;",
                  "`spb export` embeds them for an offline Harbor task.", ""])
    return "\n".join(lines)


def _load_retired(path):
    path = Path(path) if path else Path("catalog/retired.json")
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(document, dict), "retired file must be an object")
    return {task_id: str(reason) for task_id, reason in document.items()}


def _materials(record, artifact_repo, *, text_cache=None, token=None):
    values = {}
    for role in ("report", "config"):
        entry = record["texts"][role]
        if text_cache is not None and role in text_cache:
            values[role] = text_cache[role]
            continue
        if text_cache is not None and entry["sha256"] in text_cache:
            values[role] = text_cache[entry["sha256"]]
            continue
        with tempfile.TemporaryDirectory(prefix="spb-material-") as tmp:
            target = Path(tmp) / f"{role}.txt"
            digest = hfstore.download_file(
                artifact_repo, entry["path"], target, token=token)
            require(digest == entry["sha256"],
                    f"material {role} does not match the catalog digest")
            values[role] = target.read_text(encoding="utf-8")
    return values


def release(config, *, catalog_path="catalog/tasks.jsonl",
            release_path="catalog/release.json", retired_path=None,
            artifact_repo=None, bench_repo=None, token=None, upload=True,
            dry_run=False, text_cache=None, package_cache=None):
    """Build and (optionally) upload packages for every active catalog task."""
    artifact_repo = artifact_repo or config.storage.artifacts_repo
    bench_repo = bench_repo or config.storage.bench_repo
    catalog = load_catalog(catalog_path)
    previous = _load_release(release_path)
    retired = _load_retired(retired_path)
    files = {}
    tasks = {}
    built = []
    for task_id, record in sorted(catalog.items()):
        if task_id in retired:
            continue
        materials = _materials(record, artifact_repo,
                               text_cache=text_cache, token=token)
        tarball = build_package(record, materials, config=config)
        digest = sha256_hex(tarball)
        package_name = f"{task_id}-{digest[:12]}.tar.gz"
        package_path = f"tasks/{package_name}"
        existing = (previous.get("tasks") or {}).get(task_id)
        unchanged = (existing is not None
                     and existing.get("sha256") == digest
                     and existing.get("path") == package_path)
        tasks[task_id] = {
            "package": package_name,
            "path": package_path,
            "sha256": digest,
            "size": len(tarball),
            "active": True,
        }
        if not unchanged:
            files[package_path] = tarball
            built.append(task_id)
        if package_cache is not None:
            target = Path(package_cache) / package_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tarball)
    release_document = {
        "schema_version": "1.0",
        "created_at": utc(dt.datetime.now(dt.timezone.utc).isoformat()),
        "artifact_repo": artifact_repo,
        "tasks": tasks,
        "retired": retired,
    }
    release_id = sha256_hex(canonical_text(release_document))[:16]
    release_document["release_id"] = release_id
    manifest_bytes = (json.dumps(release_document, sort_keys=True, indent=1)
                      + "\n").encode("utf-8")
    catalog_bytes = Path(catalog_path).read_bytes()
    readme = _bench_readme(tasks, retired, release_id).encode("utf-8")
    files["release.json"] = manifest_bytes
    files["catalog.jsonl"] = catalog_bytes
    files["README.md"] = readme
    if not dry_run and upload and files:
        # Packages first, then the manifest/catalog/README: a consumer must
        # never see a release.json that points at a package not uploaded yet.
        package_files = {path: raw for path, raw in files.items()
                         if path.startswith("tasks/")}
        meta_files = {path: raw for path, raw in files.items()
                      if not path.startswith("tasks/")}
        revision = None
        if package_files:
            revision = hfstore.upload_files(
                bench_repo, package_files, token=token,
                commit_message=f"release {release_id}: {len(built)} package(s)",
                private=False)
        if meta_files:
            revision = hfstore.upload_files(
                bench_repo, meta_files, token=token,
                commit_message=f"release {release_id}: manifest",
                private=False) or revision
    else:
        revision = None
    if not dry_run:
        Path(release_path).parent.mkdir(parents=True, exist_ok=True)
        Path(release_path).write_text(
            json.dumps(release_document, sort_keys=True, indent=1) + "\n",
            encoding="utf-8")
    return {
        "release_id": release_id,
        "active_tasks": len(tasks),
        "built": built,
        "uploaded_files": len(files),
        "bench_revision": revision,
        "release_path": str(release_path),
    }


__all__ = ["release"]
