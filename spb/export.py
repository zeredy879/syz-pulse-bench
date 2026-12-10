"""Export one released Harbor task with its archived assets embedded.

The bench package references content-addressed artifacts so that the bench
repository stays small.  A consumer that needs a fully offline Harbor task (or
an environment without build-time network) runs ``spb export``: it downloads the
package and the exact kernel/disk/mount blobs and places them in the task's
``environment/assets`` and ``tests/assets`` directories.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
from pathlib import Path

from .canonical import ContractError, require, sha256_hex
from .catalog import load_catalog
from . import hfstore


def _load_release(path):
    require(Path(path).is_file(), f"release manifest not found: {path}")
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    require(isinstance(document.get("tasks"), dict), "invalid release manifest")
    return document


def _extract(blob, out_dir):
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise ContractError(f"export directory is not empty: {out}")
    out.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive.getmembers():
            name = member.name
            require(not name.startswith("/") and ".." not in name.split("/"),
                    f"unsafe package member: {name!r}")
        archive.extractall(out)
    for path in out.rglob("*.sh"):
        path.chmod(0o755)


def export(config, task_id, out_dir, *, release_path="catalog/release.json",
           catalog_path="catalog/tasks.jsonl", bench_repo=None,
           artifact_repo=None, token=None, package_cache=None,
           artifact_cache=None):
    bench_repo = bench_repo or config.storage.bench_repo
    artifact_repo = artifact_repo or config.storage.artifacts_repo
    release = _load_release(release_path)
    entry = release["tasks"].get(task_id)
    require(entry is not None, f"{task_id} is not active in the release")
    catalog = load_catalog(catalog_path)
    record = catalog.get(task_id)
    require(record is not None, f"{task_id} is not in the catalog")
    package_path = Path(package_cache) / entry["package"] if package_cache else None
    if package_path is not None and package_path.is_file():
        blob = package_path.read_bytes()
        require(sha256_hex(blob) == entry["sha256"],
                "cached package does not match the release digest")
    else:
        with __import__("tempfile").TemporaryDirectory(prefix="spb-package-") as tmp:
            target = Path(tmp) / entry["package"]
            digest = hfstore.download_file(
                bench_repo, entry["path"], target, token=token)
            require(digest == entry["sha256"], "downloaded package digest mismatch")
            blob = target.read_bytes()
    _extract(blob, out_dir)
    out = Path(out_dir)
    for role, asset in sorted(record["assets"].items()):
        if role == "vmlinux":
            continue  # archive-only, not needed to boot
        sha = asset["sha256"]
        local = None
        if artifact_cache is not None:
            for candidate in (Path(artifact_cache) / sha,
                              Path(artifact_cache) / "blobs" / sha):
                if candidate.is_file():
                    local = candidate
                    break
        if local is None:
            with __import__("tempfile").TemporaryDirectory(prefix="spb-artifact-") as tmp:
                target = Path(tmp) / sha
                digest = hfstore.download_file(
                    artifact_repo, asset["path"], target, token=token)
                require(digest == sha, f"artifact {role} digest mismatch")
                raw = target.read_bytes()
        else:
            raw = local.read_bytes()
            require(sha256_hex(raw) == sha, f"cached artifact {role} is corrupt")
        for tree in ("environment", "tests"):
            target = out / tree / "assets" / sha
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
    return {"task_id": task_id, "out_dir": str(out),
            "assets": sorted(role for role in record["assets"] if role != "vmlinux")}


__all__ = ["export"]
