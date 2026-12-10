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


def _bench_readme(tasks, retired, release_id, config):
    dataset = config.harbor.dataset
    hub_url = f"https://hub.harborframework.com/datasets/{dataset}"
    lines = [
        "---",
        "license: mit",
        "language:",
        "  - en",
        "pretty_name: Syz Pulse Bench",
        "tags:",
        "  - linux-kernel",
        "  - security",
        "  - vulnerability-reproduction",
        "  - agent-benchmark",
        "  - runtime-verification",
        "  - harbor",
        "size_categories:",
        "  - n<1K",
        "---",
        "",
        "# Syz Pulse Bench",
        "",
        "**Runtime-only tasks for reproducing real Linux kernel crashes.**",
        "",
        "Each task starts from a syzbot report with a C reproducer and includes the",
        "exact prebuilt kernel and disk image that produced the crash. The agent",
        "writes one C PoC; a QEMU verifier boots the archived build and checks the",
        "recorded crash signature. Reward is 1 or 0, with no static grader and no",
        "LLM judge.",
        "",
        f"- Harbor Hub dataset: [{dataset}]({hub_url})",
        "- [GitHub repository](https://github.com/zeredy879/syz-pulse-bench)",
        "- [Community leaderboard](https://github.com/zeredy879/syz-pulse-bench#community-leaderboard)",
        "",
        "## What is in this dataset",
        "",
        "| Path | Contents |",
        "| --- | --- |",
        "| `release.json` | Current release manifest: active task IDs, package paths and SHA-256 digests |",
        "| `catalog.jsonl` | Snapshot of the append-only task catalog at release time |",
        "| `tasks/*.tar.gz` | Harbor task packages; each package references its build artifacts by hash |",
        "",
        "This repository does not store kernel, disk, vmlinux or oracle bytes.",
        "Those are in the companion artifacts dataset.",
        "",
        "## Run",
        "",
        "The primary distribution is the Harbor Hub dataset. Run the named snapshot",
        "or the rolling latest release:",
        "",
        "```bash",
        f"harbor run -d {dataset}@spb-{release_id} --agent <agent> --model <model>",
        f"harbor run -d {dataset}@latest --agent <agent> --model <model>",
        "```",
        "",
        "If you consume the Hugging Face package directly:",
        "",
        "```bash",
        f"hf download {config.storage.bench_repo} \\",
        '  "tasks/<package>.tar.gz" --repo-type dataset --local-dir pkgs',
        "",
        "mkdir -p task",
        'tar -xzf "pkgs/tasks/<package>.tar.gz" -C task',
        "harbor lint task",
        "harbor run --path task --agent <agent> --model <model>",
        "```",
        "",
        "The image build downloads the kernel and disk from the artifacts dataset",
        "and verifies their hashes. The agent and verifier containers run offline.",
        "",
        "## Snapshot",
        "",
        f"Release `{release_id}` is the immutable snapshot id used by the community",
        "leaderboard. The `latest` tag follows the active release; the release id tag",
        "does not move. Retired tasks stay archived and remain available in historical",
        "snapshots.",
        "",
        "## Task contract",
        "",
        "- Agent network: offline. Deliverable: `/app/poc.c`.",
        "- Verifier: separate offline container, QEMU boot, binary reward.",
        "- Target: tokens from `tests/fixtures.json` must appear after the `SPB-POC-RUN` marker.",
        "- Public packages contain no reference solution; the original syzbot C reproducer stays in the artifacts dataset.",
        "",
        "## Links",
        "",
        f"- [Harbor Hub dataset]({hub_url})",
        "- [GitHub repository](https://github.com/zeredy879/syz-pulse-bench)",
        "- [Artifacts dataset](https://huggingface.co/datasets/zeredy879/syz-pulse-bench-artifacts)",
        "- [Workflow](https://github.com/zeredy879/syz-pulse-bench/blob/main/docs/WORKFLOW.md)",
        "- [Harbor task format](https://github.com/zeredy879/syz-pulse-bench/blob/main/docs/HARBOR.md)",
        "- [Evaluation protocol](https://github.com/zeredy879/syz-pulse-bench/blob/main/leaderboard/protocol.md)",
        "",
        "## License",
        "",
        "Benchmark metadata, packages, verifier and documentation are MIT licensed.",
        "Kernel code and kernel images remain GPL-2.0-or-later; syzbot reports and",
        "disk images retain their upstream terms.",
        "",
    ]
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
        # Always include packages in the upload tree.  They are small (tens of
        # KiB), and this guarantees a manifest commit can never reference a
        # package that only exists in a local previous manifest.
        files[package_path] = tarball
        if not unchanged:
            built.append(task_id)
        if package_cache is not None:
            target = Path(package_cache) / package_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tarball)
    content = {
        "schema_version": "1.0",
        "artifact_repo": artifact_repo,
        "harbor": {
            "namespace": config.harbor.namespace,
            "dataset": config.harbor.dataset,
            "public": config.harbor.public,
        },
        "tasks": tasks,
        "retired": retired,
    }
    release_id = sha256_hex(canonical_text(content))[:16]
    previous_id = previous.get("release_id")
    changed = previous_id != release_id
    created_at = (previous.get("created_at")
                  if not changed and previous.get("created_at")
                  else utc(dt.datetime.now(dt.timezone.utc).isoformat()))
    release_document = dict(content, release_id=release_id, created_at=created_at)
    manifest_bytes = (json.dumps(release_document, sort_keys=True, indent=1)
                      + "\n").encode("utf-8")
    revision = None
    if changed and not dry_run:
        catalog_bytes = Path(catalog_path).read_bytes()
        readme = _bench_readme(tasks, retired, release_id, config).encode("utf-8")
        files["release.json"] = manifest_bytes
        files["catalog.jsonl"] = catalog_bytes
        files["README.md"] = readme
        if upload:
            revision = hfstore.upload_tree(
                bench_repo, files, token=token,
                commit_message=f"release {release_id}: {len(built)} package(s)",
                private=False)
        Path(release_path).parent.mkdir(parents=True, exist_ok=True)
        Path(release_path).write_text(
            json.dumps(release_document, sort_keys=True, indent=1) + "\n",
            encoding="utf-8")
    return {
        "release_id": release_id,
        "changed": changed,
        "previous_release_id": previous_id,
        "active_tasks": len(tasks),
        "built": built,
        "uploaded_files": len(files) if changed else 0,
        "bench_revision": revision,
        "release_path": str(release_path),
    }


__all__ = ["release"]
