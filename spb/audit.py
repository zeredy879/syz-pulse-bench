"""Independent audit: catalog ↔ archived artifacts ↔ released packages."""

from __future__ import annotations

import json
from pathlib import Path

from .canonical import require, sha256_hex
from .catalog import catalog_digest, load_catalog
from .harbor_publish import DEFAULT_STATE, load_state
from .snapshots import REFERENCE_FILE, SNAPSHOT_DIR, verifier_revision


def _release(path):
    path = Path(path)
    if not path.is_file():
        return {"tasks": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _harbor_audit(config, release, catalog, findings, warnings, *,
                  state_path=DEFAULT_STATE, snapshot_dir=SNAPSHOT_DIR,
                  reference_file=REFERENCE_FILE):
    """Check the local cross-platform publication record and snapshots."""
    report = {"dataset": config.harbor.dataset, "state": None, "snapshot": None}
    if not release:
        return report
    release_id = release.get("release_id")
    active = set((release.get("tasks") or {})) - set(release.get("retired") or {})
    state = load_state(state_path)
    report["state"] = state
    if state is None:
        warnings.append("Harbor publication state is missing; the native dataset has not been published")
    else:
        if state.get("release_id") != release_id:
            findings.append(
                f"Harbor state release {state.get('release_id')} != release manifest {release_id}")
        if state.get("dataset") != config.harbor.dataset:
            findings.append("Harbor state dataset does not match config")
        if state.get("status") == "synced":
            if "latest" not in (state.get("tags") or []):
                findings.append("Harbor synced state is missing the latest tag")
            if f"spb-{release_id}" not in (state.get("tags") or []):
                findings.append("Harbor synced state is missing the release snapshot tag")
        elif state.get("status") == "pending":
            if "credentials-missing" in str(state.get("error")):
                warnings.append(
                    "Harbor publication is pending: HARBOR_API_KEY is not configured")
            else:
                findings.append(
                    f"Harbor publication is pending: {state.get('error') or 'unknown error'}")
        else:
            findings.append(f"unknown Harbor publication status: {state.get('status')!r}")
        if state.get("status") == "synced":
            expected = report.get("snapshot") or {}
            state_tasks = state.get("tasks") or {}
            if state_tasks:
                for task_id in active:
                    info = state_tasks.get(task_id)
                    if not isinstance(info, dict):
                        findings.append(f"Harbor state is missing task {task_id}")
                    elif info.get("harbor_name") != f"{config.harbor.namespace}/{task_id}":
                        findings.append(f"Harbor state has an unexpected name for {task_id}")
    snapshot_path = Path(snapshot_dir) / f"{release_id}.json"
    snapshot = None
    if not snapshot_path.is_file():
        findings.append(f"snapshot is missing for release {release_id}")
    else:
        try:
            snapshot = __import__("json").loads(snapshot_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            findings.append(f"snapshot is unreadable: {exc}")
        if snapshot is not None:
            report["snapshot"] = {
                "snapshot_id": snapshot.get("snapshot_id"),
                "release_id": snapshot.get("release_id"),
                "task_count": snapshot.get("task_count"),
                "dataset_content_hash": snapshot.get("dataset_content_hash"),
                "harbor_status": (snapshot.get("harbor") or {}).get("status"),
            }
            if snapshot.get("release_id") != release_id:
                findings.append("snapshot release id does not match the release manifest")
            snapshot_tasks = {row.get("task_id"): row
                              for row in snapshot.get("tasks") or []
                              if isinstance(row, dict)}
            if set(snapshot_tasks) != active:
                findings.append("snapshot task membership does not match the active release")
            if snapshot.get("task_count") != len(active):
                findings.append("snapshot task count does not match the active release")
            if snapshot.get("dataset_name") != config.harbor.dataset:
                findings.append("snapshot dataset name does not match config")
            if snapshot.get("verifier_revision") != verifier_revision():
                findings.append("snapshot verifier revision does not match the current verifier")
            for task_id, entry in (release.get("tasks") or {}).items():
                row = snapshot_tasks.get(task_id)
                if row is None:
                    continue
                if row.get("package_sha256") != entry.get("sha256"):
                    findings.append(f"snapshot package digest mismatch for {task_id}")
                if row.get("harbor_name") != f"{config.harbor.namespace}/{task_id}":
                    findings.append(f"snapshot Harbor task name mismatch for {task_id}")
            snapshot_harbor = snapshot.get("harbor") or {}
            if state and state.get("status") == "synced":
                if snapshot_harbor.get("status") != "synced":
                    findings.append("publication state is synced but the snapshot does not record it")
                elif snapshot_harbor.get("content_hash") != state.get("dataset_content_hash"):
                    findings.append("snapshot Harbor content hash does not match publication state")
                elif snapshot_harbor.get("revision") != state.get("revision"):
                    findings.append("snapshot Harbor revision does not match publication state")
            if snapshot_harbor.get("status") == "synced" and state and state.get("status") != "synced":
                findings.append("snapshot says Harbor synced but publication state does not")
    reference_path = Path(reference_file)
    if reference_path.is_file():
        try:
            reference = __import__("json").loads(reference_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            findings.append(f"reference snapshot is unreadable: {exc}")
        else:
            report["reference"] = reference
            path = reference.get("snapshot_path")
            if not path or not Path(path).is_file():
                findings.append("reference snapshot points at a missing snapshot file")
            elif reference.get("release_id") != release_id:
                warnings.append("reference snapshot is historical; it is not the current release")
    else:
        warnings.append("reference snapshot is not configured")
    return report


def audit(config, *, catalog_path="catalog/tasks.jsonl",
          release_path="catalog/release.json", remote=True, token=None,
          verify_assets=False, harbor=True, state_path=DEFAULT_STATE,
          snapshot_dir=SNAPSHOT_DIR, reference_file=REFERENCE_FILE):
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
    harbor_report = (_harbor_audit(
                         config, release, catalog, findings, warnings,
                         state_path=state_path, snapshot_dir=snapshot_dir,
                         reference_file=reference_file)
                     if harbor else {"skipped": True})
    if not remote:
        return {"ok": not findings, "findings": findings, "warnings": warnings,
                "catalog_digest": catalog_digest(catalog),
                "catalog_tasks": len(catalog), "release_tasks": len(active),
                "harbor": harbor_report}
    from . import hfstore
    if not hfstore.hf_available():
        warnings.append("huggingface_hub is not installed; remote audit skipped")
        return {"ok": not findings, "findings": findings, "warnings": warnings,
                "catalog_tasks": len(catalog), "release_tasks": len(active),
                "harbor": harbor_report}
    token = token or hfstore.token_from_env()
    try:
        remote_artifacts = hfstore.remote_files(config.storage.artifacts_repo, token=token)
        remote_bench = hfstore.remote_files(config.storage.bench_repo, token=token)
    except Exception as exc:  # noqa: BLE001
        findings.append(f"remote listing failed: {exc}")
        return {"ok": False, "findings": findings, "warnings": warnings,
                "catalog_tasks": len(catalog), "release_tasks": len(active),
                "harbor": harbor_report}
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
            "catalog_tasks": len(catalog), "release_tasks": len(active),
            "harbor": harbor_report}


__all__ = ["audit"]
