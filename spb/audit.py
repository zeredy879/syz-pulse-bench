"""Independent audit: catalog ↔ archived artifacts ↔ released packages."""

from __future__ import annotations

import json
from pathlib import Path

from .canonical import require, sha256_hex
from .catalog import catalog_digest, load_catalog


def _release(path):
    path = Path(path)
    if not path.is_file():
        return {"tasks": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def audit(config, *, catalog_path="catalog/tasks.jsonl",
          release_path="catalog/release.json", remote=True, token=None,
          verify_assets=False):
    findings = []
    warnings = []
    catalog = load_catalog(catalog_path)
    release = _release(release_path)
    active = release.get("tasks") or {}
    missing_packages = sorted(set(catalog) - set(active))
    if missing_packages:
        warnings.append(f"{len(missing_packages)} catalog task(s) not released yet")
    stale = sorted(set(active) - set(catalog))
    if stale:
        findings.append(f"release references unknown tasks: {stale[:5]}")
    for task_id, record in catalog.items():
        for role, asset in record["assets"].items():
            if asset.get("repo") != config.storage.artifacts_repo:
                findings.append(f"{task_id}: {role} uses an unexpected artifact repo")
    if not remote:
        return {"ok": not findings, "findings": findings, "warnings": warnings,
                "catalog_digest": catalog_digest(catalog),
                "catalog_tasks": len(catalog), "release_tasks": len(active)}
    from . import hfstore
    if not hfstore.hf_available():
        warnings.append("huggingface_hub is not installed; remote audit skipped")
        return {"ok": not findings, "findings": findings, "warnings": warnings,
                "catalog_tasks": len(catalog), "release_tasks": len(active)}
    token = token or hfstore.token_from_env()
    try:
        remote_artifacts = hfstore.remote_files(config.storage.artifacts_repo, token=token)
        remote_bench = hfstore.remote_files(config.storage.bench_repo, token=token)
    except Exception as exc:  # noqa: BLE001
        findings.append(f"remote listing failed: {exc}")
        return {"ok": False, "findings": findings, "warnings": warnings,
                "catalog_tasks": len(catalog), "release_tasks": len(active)}
    for task_id, record in catalog.items():
        entries = list(record["assets"].values())
        entries.extend(record["texts"][role]
                       for role in ("report", "config", "repro"))
        for entry in entries:
            path = entry["path"]
            size = remote_artifacts.get(path)
            if size is None:
                findings.append(f"{task_id}: missing artifact {path}")
            elif size != entry["size"]:
                findings.append(f"{task_id}: artifact size mismatch {path}")
            elif verify_assets:
                import tempfile
                with tempfile.TemporaryDirectory(prefix="spb-audit-") as tmp:
                    digest = hfstore.download_file(
                        config.storage.artifacts_repo, path,
                        Path(tmp) / Path(path).name, token=token)
                if digest != entry["sha256"]:
                    findings.append(f"{task_id}: artifact digest mismatch {path}")
    for task_id, entry in active.items():
        if remote_bench.get(entry["path"]) != entry["size"]:
            findings.append(f"{task_id}: released package missing or size mismatch")
    return {"ok": not findings, "findings": findings, "warnings": warnings,
            "catalog_digest": catalog_digest(catalog),
            "catalog_tasks": len(catalog), "release_tasks": len(active)}


__all__ = ["audit"]
