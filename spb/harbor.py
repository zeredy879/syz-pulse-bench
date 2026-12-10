"""Materialize one captured task record as a generic Harbor task package.

The package contains no reference solution: the public bench is rollout-ready,
while the original syzbot C reproducer stays in the archive for audit and
optional reference use.  Assets are referenced by digest; the Dockerfiles fetch
them at image build time, and ``spb export`` can replace that fetch with an
embedded copy for a fully offline task.
"""

from __future__ import annotations

import json
from pathlib import Path

from .canonical import ContractError, canonical_text, require, sha256_hex
from .packaging import pack

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def _template(name):
    path = TEMPLATES / name
    require(path.is_file(), f"missing task template: {name}")
    return path.read_text(encoding="utf-8")


def _render(text, values):
    for key, value in values.items():
        text = text.replace("${" + key + "}", str(value))
    require("${" not in text, "unrendered template placeholder remains")
    return text


def _public_assets(record):
    """Assets the agent/verifier may need; vmlinux is archive-only."""
    assets = {}
    for role, asset in record["assets"].items():
        if role == "vmlinux":
            continue
        assets[role] = {
            "repo": asset["repo"], "path": asset["path"],
            "sha256": asset["sha256"], "size": asset["size"],
            "md5": asset["md5"], "compression": asset["compression"],
        }
    return assets


def harbor_task_name(task_id, config):
    return f"{config.harbor.namespace}/{task_id}"


def build_package(record, materials, *, config):
    """Return the package bytes for one catalog record.

    ``materials`` must contain the sanitized ``report`` and ``config`` text.
    """
    require("report" in materials and "config" in materials,
            "task package needs report and config material")
    task_id = record["task_id"]
    assets = _public_assets(record)
    fixtures = {
        "schema_version": "1.0",
        "task_id": task_id,
        "target": record["target"],
        "marker": "SPB-POC-RUN",
        "assets": assets,
        "timeouts": {
            "boot": config.verifier.boot_timeout_sec,
            "run": config.verifier.run_timeout_sec,
        },
    }
    values = {
        "TASK_ID": task_id,
        "HARBOR_TASK_NAME": harbor_task_name(task_id, config),
        "KERNEL_COMMIT": record["kernel_commit"],
        "CRASH_CLASS": record["crash_class"],
        "FEED_STATUS": record["feed_status"],
        "CAPTURED_AT": record["captured_at"],
        "VERIFIER_TIMEOUT_SEC": f"{config.verifier.verifier_timeout_sec:.1f}",
        "AGENT_TIMEOUT_SEC": config.verifier.agent_timeout_sec,
        "BUILD_TIMEOUT_SEC": config.verifier.build_timeout_sec,
    }
    files = {
        "task.toml": _render(_template("task.toml.tmpl"), values).encode("utf-8"),
        "instruction.md": _template("instruction.md").encode("utf-8"),
        "environment/Dockerfile": _template("environment/Dockerfile").encode("utf-8"),
        "environment/fetch_assets.py": _template("environment/fetch_assets.py").encode("utf-8"),
        "environment/run_poc.py": _template("environment/run_poc.py").encode("utf-8"),
        "environment/workspace/README.txt": _template("environment/workspace/README.txt").encode("utf-8"),
        "environment/workspace/crash_report.txt": materials["report"].encode("utf-8"),
        "environment/workspace/kernel_config.txt": materials["config"].encode("utf-8"),
        "environment/workspace/assets.json": canonical_text({"assets": assets}),
        "environment/assets/.keep": b"",
        "tests/Dockerfile": _template("tests/Dockerfile").encode("utf-8"),
        "tests/fetch_assets.py": _template("tests/fetch_assets.py").encode("utf-8"),
        "tests/test.sh": _template("tests/test.sh").encode("utf-8"),
        "tests/poc_runner.py": _template("tests/poc_runner.py").encode("utf-8"),
        "tests/fixtures.json": canonical_text(fixtures),
        "tests/assets/.keep": b"",
    }
    tarball = pack(files)
    return tarball


def package_digest(tarball):
    return sha256_hex(tarball)


__all__ = ["build_package", "harbor_task_name", "package_digest"]
