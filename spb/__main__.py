"""Command line interface for the runtime capture/release benchmark."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from .__init__ import __version__
from .canonical import ContractError
from .catalog import append_screens, append_task, load_catalog
from .config import load_config


def _json(value):
    print(json.dumps(value, indent=1, sort_keys=True))


def _now(value):
    if value is None:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _source(config, cache_dir=None):
    from .syzbot import Syzbot, ResponseCache
    cache = ResponseCache(cache_dir) if cache_dir else None
    return Syzbot(config.source, cache)


def _artifact_readme(catalog):
    lines = [
        "# Syz Pulse Bench build artifacts", "",
        "This evaluation-only repository stores the exact kernel builds and",
        "materials behind runtime PoC tasks. syzbot deletes its build assets",
        "roughly 30 days after a fix, so capture archives them here by SHA-256.",
        "", "| task | crash class | kernel commit | artifacts |", "| --- | --- | --- | --- |",
    ]
    for task_id, record in sorted(catalog.items()):
        roles = ", ".join(sorted(record["assets"]))
        lines.append(f"| `{task_id}` | {record['crash_class']} | "
                     f"`{record['kernel_commit'][:12]}` | {roles} |")
    lines.extend([
        "", "Kernel images are GPL-2.0-or-later Linux kernel binaries; the disk",
        "image is the syzbot test image published with the report. Original",
        "source URLs, sizes and MD5 values are recorded in `index.json`.",
        "This repository is marked evaluation-only.",
        "",
    ])
    return ("\n".join(lines)).encode("utf-8")


def command_capture(arguments):
    from .artifacts import ArtifactStore
    from .capture import capture
    from . import hfstore

    config = load_config(arguments.config)
    source = _source(config, arguments.cache_dir)
    store = ArtifactStore(arguments.artifact_dir)
    try:
        result = capture(
            config, source=source, store=store,
            catalog_path=arguments.catalog, screen_path=arguments.screens,
            max_tasks=arguments.max_tasks, max_inspections=arguments.max_inspections,
            now=_now(arguments.now), dry_run=True)
    finally:
        source.close()
    if arguments.dry_run:
        _json(result.summary())
        return 0
    upload_revision = None
    uploads = dict(result.uploads)
    merged = load_catalog(arguments.catalog)
    for record in result.records:
        merged[record["task_id"]] = record
    index = {"schema_version": "1.0", "catalog_digest": __import__("spb.catalog", fromlist=["catalog_digest"]).catalog_digest(merged), "tasks": merged}
    uploads["index.json"] = (json.dumps(index, indent=1, sort_keys=True) + "\n").encode("utf-8")
    uploads["README.md"] = _artifact_readme(merged)
    if arguments.upload:
        token = hfstore.token_from_env()
        if not token:
            print("spb: capture upload requires HF_TOKEN", file=sys.stderr)
            return 4
        try:
            existing = hfstore.remote_files(config.storage.artifacts_repo, token=token)
        except Exception:
            existing = {}
        changed = {}
        for path, raw in uploads.items():
            if existing.get(path) == len(raw):
                continue
            changed[path] = raw
        try:
            # Upload data first and the index/README last: an index must never
            # point at blobs that are not visible remotely yet.
            data_files = {path: raw for path, raw in changed.items()
                          if path not in ("index.json", "README.md")}
            index_files = {path: raw for path, raw in changed.items()
                           if path in ("index.json", "README.md")}
            revision = None
            if data_files:
                revision = hfstore.upload_files(
                    config.storage.artifacts_repo, data_files, token=token,
                    commit_message=f"capture {len(result.records)} runtime task(s)")
            if index_files:
                revision = hfstore.upload_files(
                    config.storage.artifacts_repo, index_files, token=token,
                    commit_message=f"capture index {len(result.records)} task(s)") or revision
        except Exception as exc:  # noqa: BLE001
            print(f"spb: artifact upload failed: {exc}", file=sys.stderr)
            return 4
        upload_revision = revision
    for record in result.records:
        append_task(record, arguments.catalog)
    append_screens(result.screens, arguments.screens)
    summary = result.summary()
    if arguments.upload:
        summary["artifacts_revision"] = upload_revision
    _json(summary)
    return 0


def command_release(arguments):
    from .release import release
    config = load_config(arguments.config)
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    result = release(
        config, catalog_path=arguments.catalog,
        release_path=arguments.release, token=token,
        upload=not arguments.no_upload, dry_run=arguments.dry_run,
        package_cache=arguments.package_cache)
    _json(result)
    return 0


def command_export(arguments):
    from .export import export
    config = load_config(arguments.config)
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    result = export(
        config, arguments.task, arguments.out,
        release_path=arguments.release, catalog_path=arguments.catalog,
        package_cache=arguments.package_cache,
        artifact_cache=arguments.artifact_cache, token=token)
    _json(result)
    return 0


def command_audit(arguments):
    from .audit import audit
    config = load_config(arguments.config)
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    report = audit(config, catalog_path=arguments.catalog,
                   release_path=arguments.release,
                   remote=not arguments.no_remote, token=token,
                   verify_assets=arguments.verify_assets)
    _json(report)
    return 0 if report["ok"] else 3


def command_catalog(arguments):
    catalog = load_catalog(arguments.catalog)
    _json({"tasks": len(catalog),
           "task_ids": sorted(catalog),
           "classes": {cls: sum(1 for r in catalog.values()
                                if r["crash_class"] == cls)
                       for cls in sorted({r["crash_class"] for r in catalog.values()})}})
    return 0


def _parser():
    parser = argparse.ArgumentParser(prog="spb", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="capture and archive runtime tasks")
    capture.add_argument("--config", type=Path, default=Path("config/capture.toml"))
    capture.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    capture.add_argument("--screens", type=Path, default=Path("catalog/screens.jsonl"))
    capture.add_argument("--artifact-dir", type=Path, default=Path("dist/artifacts"))
    capture.add_argument("--cache-dir", type=Path, default=None)
    capture.add_argument("--max-tasks", type=int, default=None)
    capture.add_argument("--max-inspections", type=int, default=None)
    capture.add_argument("--now", default=None)
    capture.add_argument("--dry-run", action="store_true")
    capture.add_argument("--no-upload", action="store_true")
    capture.add_argument("--upload", action="store_true")
    capture.set_defaults(handler=command_capture, upload=True)

    release = commands.add_parser("release", help="build Harbor packages and release")
    release.add_argument("--config", type=Path, default=Path("config/capture.toml"))
    release.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    release.add_argument("--release", type=Path, default=Path("catalog/release.json"))
    release.add_argument("--package-cache", type=Path, default=None)
    release.add_argument("--dry-run", action="store_true")
    release.add_argument("--upload", action="store_true", default=True,
                         help="upload changed packages to the bench dataset (default)")
    release.add_argument("--no-upload", action="store_true")
    release.set_defaults(handler=command_release)

    export = commands.add_parser("export", help="export one active task for offline evaluation")
    export.add_argument("--config", type=Path, default=Path("config/capture.toml"))
    export.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    export.add_argument("--release", type=Path, default=Path("catalog/release.json"))
    export.add_argument("--task", required=True)
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--package-cache", type=Path, default=None)
    export.add_argument("--artifact-cache", type=Path, default=None)
    export.set_defaults(handler=command_export)

    audit = commands.add_parser("audit", help="verify catalog, artifacts and released packages")
    audit.add_argument("--config", type=Path, default=Path("config/capture.toml"))
    audit.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    audit.add_argument("--release", type=Path, default=Path("catalog/release.json"))
    audit.add_argument("--no-remote", action="store_true")
    audit.add_argument("--verify-assets", action="store_true")
    audit.set_defaults(handler=command_audit)

    catalog = commands.add_parser("catalog", help="show the captured task catalog")
    catalog.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    catalog.set_defaults(handler=command_catalog)
    return parser


def main(argv=None):
    arguments = _parser().parse_args(argv)
    handler = arguments.handler
    try:
        return handler(arguments)
    except ContractError as exc:
        print(f"spb: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
