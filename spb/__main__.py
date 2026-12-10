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
    total = sum(asset["size"] for record in catalog.values()
                for asset in record["assets"].values())
    lines = [
        "---",
        "license: other",
        "license_name: mixed-upstream",
        "license_link: https://github.com/zeredy879/syz-pulse-bench/blob/main/LICENSE",
        "pretty_name: Syz Pulse Bench Artifacts",
        "tags:",
        "  - linux-kernel",
        "  - security",
        "  - syzbot",
        "  - evaluation-only",
        "size_categories:",
        "  - n<1K",
        "---",
        "",
        "# Syz Pulse Bench artifacts",
        "",
        "**Evaluation-only archive of the exact builds behind Syz Pulse Bench tasks.**",
        "",
        "syzbot removes downloadable build assets after a bug is fixed or marked",
        "invalid, usually within about 30 days. This dataset keeps the kernel, disk,",
        "vmlinux, filesystem image, crash report, kernel config and original C",
        "reproducer for every captured task so the benchmark can still be audited",
        "and re-run later.",
        "",
        "Do not use this dataset as a training corpus. It contains original crash",
        "reports and reproducers, and its files are here for reproducibility and",
        "verification, not as agent training data.",
        "",
        "The benchmark is published as a native Harbor Hub dataset and mirrored as",
        "Hugging Face task packages. This repository holds only the archived bytes",
        "those distributions reference.",
        "",
        "## Contents",
        "",
        "| Path | Role |",
        "| --- | --- |",
        "| `assets/kernel/` | Exact `bzImage` build, content-addressed by the catalog |",
        "| `assets/disk/` | Bootable syzbot disk image for the same build |",
        "| `assets/vmlinux/` | Unstripped kernel object, archived for symbols and audit |",
        "| `assets/mount/` | Filesystem image used by the reproducer when present |",
        "| `materials/report/` | Sanitized crash report used by the task |",
        "| `materials/config/` | Kernel config used by the task |",
        "| `oracle/` | Original syzbot C reproducer, evaluation-only |",
        "| `index.json` | Machine-readable catalog copy with source URLs, sizes, MD5 and SHA-256 |",
        "",
        f"Current catalog: **{len(catalog)} task(s)**, {total / 1e9:.2f} GB of archived binaries.",
        "",
        "## Tasks",
        "",
        "| Task | Crash class | Kernel commit | Archived roles | Oracle |",
        "| --- | --- | --- | --- | --- |",
    ]
    for task_id, record in sorted(catalog.items()):
        roles = ", ".join(sorted(record["assets"]))
        oracle = record["texts"]["repro"]["path"]
        lines.append(
            f"| `{task_id}` | {record['crash_class']} | "
            f"`{record['kernel_commit'][:12]}` | {roles} | `{oracle}` |")
    lines.extend([
        "",
        "## Integrity and provenance",
        "",
        "- Every archived file is addressed by SHA-256 and recorded in `index.json`",
        "  together with its original syzbot URL, MD5 and size.",
        "- Capture verifies the syzbot headers before writing a catalog record.",
        "- The weekly audit downloads and re-hashes archived files and released packages.",
        "- Files are never rewritten. A retired task stays archived; only the bench",
        "  release manifest changes.",
        "",
        "## Using these files",
        "",
        "Most users should consume the benchmark through the companion bench dataset",
        "or `spb export`. To inspect or audit one build directly:",
        "",
        "```bash",
        "hf download zeredy879/syz-pulse-bench-artifacts index.json \\",
        "  --repo-type dataset --local-dir artifacts",
        "```",
        "",
        "## Links",
        "",
        "- [Bench dataset](https://huggingface.co/datasets/zeredy879/syz-pulse-bench)",
        "- [Harbor Hub dataset](https://hub.harborframework.com/datasets/zeredy879/syz-pulse-bench)",
        "- [Community leaderboard](https://github.com/zeredy879/syz-pulse-bench#community-leaderboard)",
        "- [GitHub repository](https://github.com/zeredy879/syz-pulse-bench)",
        "- [Workflow](https://github.com/zeredy879/syz-pulse-bench/blob/main/docs/WORKFLOW.md)",
        "",
        "## License",
        "",
        "The benchmark catalog and metadata are MIT licensed. Linux kernel code and",
        "kernel images remain GPL-2.0-or-later. syzbot reports, configs, disk images",
        "and C reproducers retain their upstream terms; this dataset does not",
        "relicense them.",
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
        upload_revision = None
        if changed:
            try:
                upload_revision = hfstore.upload_tree(
                    config.storage.artifacts_repo, changed, token=token,
                    commit_message=f"capture {len(result.records)} runtime task(s)")
            except Exception as exc:  # noqa: BLE001
                print(f"spb: artifact upload failed: {exc}", file=sys.stderr)
                return 4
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


def command_harbor_publish(arguments):
    from .harbor_publish import publish, load_state
    from .snapshots import (REFERENCE_FILE, SNAPSHOT_DIR, complete_publication,
                            load_reference, snapshot_document, write_reference,
                            write_snapshot)
    config = load_config(arguments.config)
    release = json.loads(Path(arguments.release).read_text(encoding="utf-8"))
    result = publish(
        config, release, build_dir=arguments.build_dir,
        package_cache=arguments.package_cache,
        token=os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN"),
        state_path=arguments.state, dry_run=arguments.dry_run,
        force=arguments.force,
        allow_missing_credentials=arguments.allow_missing_credentials)
    if arguments.dry_run:
        _json(result)
        return 0
    state = load_state(arguments.state) or {}
    snapshot_path = Path(arguments.snapshot_dir) / (release["release_id"] + ".json")
    if not snapshot_path.exists():
        document = snapshot_document(
            config, release, result.get("tasks") or {},
            result.get("dataset_content_hash") or "",
            state, catalog_path=arguments.catalog,
            created_at=release.get("created_at"))
        path, created = write_snapshot(document, arguments.snapshot_dir)
        result["snapshot_id"] = document["snapshot_id"]
        result["snapshot_path"] = str(path)
        result["snapshot_created"] = created
        if arguments.reference and not Path(arguments.reference_file).exists():
            write_reference(document, arguments.reference_file,
                            reason="initial reference snapshot")
            result["reference_created"] = True
    else:
        existing = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if (state.get("status") == "synced"
                and (existing.get("harbor") or {}).get("status") != "synced"):
            existing = complete_publication(snapshot_path, state)
        result["snapshot_id"] = existing.get("snapshot_id")
        result["snapshot_path"] = str(snapshot_path)
        result["snapshot_created"] = False
    if arguments.reference and not Path(arguments.reference_file).exists():
        existing = json.loads(snapshot_path.read_text(encoding="utf-8"))
        write_reference(existing, arguments.reference_file,
                        reason="initial reference snapshot")
        result["reference_created"] = True
    _json(result)
    return int(result.get("exit_code", 0))


def command_snapshot(arguments):
    from .snapshots import REFERENCE_FILE, SNAPSHOT_DIR, load_reference, set_reference
    if arguments.action == "set-reference":
        reference = set_reference(
            arguments.release_id, snapshot_dir=arguments.snapshot_dir,
            path=arguments.reference_file, reason=arguments.reason)
        _json(reference)
        return 0
    reference = load_reference(arguments.reference_file)
    snapshot_path = Path(arguments.snapshot_dir) / (reference["release_id"] + ".json")
    document = json.loads(snapshot_path.read_text(encoding="utf-8"))
    _json({"reference": reference, "snapshot": document})
    return 0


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

    from .leaderboard import register as register_leaderboard
    register_leaderboard(commands)

    harbor = commands.add_parser("harbor-publish",
                                 help="publish the active release as a native Harbor Hub dataset")
    harbor.add_argument("--config", type=Path, default=Path("config/capture.toml"))
    harbor.add_argument("--catalog", type=Path, default=Path("catalog/tasks.jsonl"))
    harbor.add_argument("--release", type=Path, default=Path("catalog/release.json"))
    harbor.add_argument("--build-dir", type=Path, default=Path("dist/harbor"))
    harbor.add_argument("--package-cache", type=Path, default=None)
    harbor.add_argument("--state", type=Path, default=Path("catalog/harbor-publication.json"))
    harbor.add_argument("--snapshot-dir", type=Path, default=Path("catalog/snapshots"))
    harbor.add_argument("--reference-file", type=Path, default=Path("catalog/reference-snapshot.json"))
    harbor.add_argument("--no-reference", dest="reference", action="store_false", default=True)
    harbor.add_argument("--dry-run", action="store_true")
    harbor.add_argument("--force", action="store_true")
    harbor.add_argument("--allow-missing-credentials", action="store_true")
    harbor.set_defaults(handler=command_harbor_publish)

    snapshot = commands.add_parser("snapshot", help="inspect or set the reference snapshot")
    snapshot.add_argument("action", choices=("show", "set-reference"))
    snapshot.add_argument("release_id", nargs="?", default=None)
    snapshot.add_argument("--snapshot-dir", type=Path, default=Path("catalog/snapshots"))
    snapshot.add_argument("--reference-file", type=Path, default=Path("catalog/reference-snapshot.json"))
    snapshot.add_argument("--reason", default="manual reference")
    snapshot.set_defaults(handler=command_snapshot)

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
