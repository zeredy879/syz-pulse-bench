"""Capture: turn syzbot reports into archived runtime task records.

The capture line is intentionally independent from packaging.  It decides which
bugs become tasks, downloads every byte the task will ever need, verifies the
syzbot metadata, and appends one immutable record to the catalog.  A later
release run turns those records into Harbor packages without touching syzbot.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import targets
from .artifacts import ArtifactError, ArtifactStore
from .canonical import ContractError, canonical_text, require, sha256_hex, stamp, utc, utc_now
from .catalog import (append_screens, append_task, load_catalog, load_screens,
                      task_id_for, validate_screen_record, validate_task_record)
from .config import Config
from .model import BUG_ID_RE, COMMIT_RE

#: Role order determines download order and how the task's assets are rendered.
ROLE_DIRS = {"kernel": "assets/kernel", "disk": "assets/disk",
             "vmlinux": "assets/vmlinux"}
TEXT_DIRS = {"report": "materials/report", "config": "materials/config",
             "repro": "oracle"}
DEFAULT_TARGETS = ("KASAN", "general protection fault", "BUG", "UBSAN", "WARNING")


@dataclass
class CaptureResult:
    records: list = field(default_factory=list)
    screens: list = field(default_factory=list)
    uploads: dict = field(default_factory=dict)  # remote path -> bytes
    inspected: int = 0
    skipped: dict = field(default_factory=dict)

    def accepted_ids(self):
        return [record["task_id"] for record in self.records]

    def summary(self):
        return {"inspected": self.inspected,
                "captured": len(self.records),
                "task_ids": self.accepted_ids(),
                "skipped": dict(self.skipped)}


def _count(counter, key):
    counter[key] = counter.get(key, 0) + 1


def _instant(value):
    if value is None:
        return None
    try:
        return dt.datetime.fromisoformat(utc(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def freshness_score(bug, feed_status, now):
    """0..100; newer crashes / fixes get captured first."""
    candidates = [bug.get("last_crash"), bug.get("first_crash")]
    if feed_status == "fixed":
        candidates.append(bug.get("fix_time"))
    instants = [item for item in (_instant(value) for value in candidates) if item]
    if not instants:
        return 20
    newest = max(instants)
    age = max(0.0, (now - newest).total_seconds() / 86400.0)
    return max(0, min(100, int(100 - age)))


def crash_priority(crash_class, freshness):
    weight = targets.CLASS_WEIGHTS.get(crash_class, 10)
    return weight * 100 + freshness


def select_crash(bug):
    """Choose a usable C crash record, preferring x86_64 and fresh builds."""
    crashes = [crash for crash in bug.get("crashes") or []
               if crash.get("c_reproducer") and crash.get("crash_report")
               and crash.get("kernel_config") and crash.get("kernel_commit")
               and COMMIT_RE.fullmatch(str(crash.get("kernel_commit") or ""))
               and crash.get("arch") == "x86_64"]

    def rank(crash):
        return (0 if crash.get("c_reproducer") else 1,
                crash.get("kernel_commit") or "",
                crash.get("title") or "")

    return sorted(crashes, key=rank, reverse=True)


def _upload_path(role, filename):
    directory = ROLE_DIRS.get(role)
    if directory is None and role.startswith("mount_"):
        directory = "assets/mount"
    require(directory is not None, f"unknown asset role: {role}")
    return f"{directory}/{filename}"


def _text_path(role, digest):
    require(role in TEXT_DIRS, f"unknown text role: {role}")
    suffix = ".c" if role == "repro" else ".txt"
    return f"{TEXT_DIRS[role]}/{digest}{suffix}"


def _parse_asset(source, url, role, store, uploads):
    meta = source.asset_meta(url)
    descriptor = store.download(
        url, expected_size=int(meta["size"]), expected_md5=meta["md5"],
        role=role)
    filename = descriptor["filename"]
    remote = _upload_path(role, filename)
    uploads[remote] = store.path(descriptor["sha256"]).read_bytes()
    return {
        "repo": None,  # filled by the caller from config
        "path": remote,
        "sha256": descriptor["sha256"],
        "size": descriptor["size"],
        "md5": descriptor["md5"],
        "compression": descriptor["compression"],
        "source_url": url,
        "source_generation": meta.get("generation", ""),
    }


def _archive_text(source, ref, role, limit, store, uploads):
    text = source.text(ref, limit)
    if role == "report":
        text = targets.sanitize_report(text, limit)
    elif role == "config":
        text = targets.sanitize_config(text, limit)
    elif role == "repro":
        text = targets.sanitize_repro(text, limit)
    else:
        raise ContractError(f"unknown text role: {role}")
    digest = sha256_hex(text.encode("utf-8"))
    remote = _text_path(role, digest)
    uploads[remote] = text.encode("utf-8")
    return {"path": remote, "sha256": digest, "size": len(text.encode("utf-8"))}


def _screen_record(issue, status, reason, now, task_id=None):
    record = {
        "schema_version": "1.0", "issue": issue, "status": status,
        "reason": reason[:300], "inspected_at": utc(now.isoformat()),
    }
    if task_id:
        record["task_id"] = task_id
    return validate_screen_record(record)


def _candidate_key(title):
    return targets.normalize_title(title).lower()


def _recent_screen(screens, issue, now, rescreen_days):
    previous = screens.get(issue)
    if previous is None:
        return False
    inspected = _instant(previous.get("inspected_at"))
    if inspected is None:
        return False
    return now - inspected < dt.timedelta(days=rescreen_days)


def capture(config: Config, *, source, store: ArtifactStore,
            catalog_path="catalog/tasks.jsonl", screen_path="catalog/screens.jsonl",
            max_tasks=None, max_inspections=None, download_budget=None,
            now=None, target_classes=None, rescreen_days=None,
            dry_run=False):
    """Run one capture pass and return the accepted records and upload files."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    max_tasks = config.capture.max_tasks_per_run if max_tasks is None else max_tasks
    max_inspections = (config.capture.max_inspections_per_run
                       if max_inspections is None else max_inspections)
    download_budget = (config.capture.max_download_bytes
                       if download_budget is None else download_budget)
    target_classes = set(target_classes or config.capture.target_classes)
    rescreen_days = config.capture.rescreen_days if rescreen_days is None else rescreen_days
    catalog = load_catalog(catalog_path)
    screens = load_screens(screen_path)
    known_titles = {_candidate_key(record["crash_title"])
                    for record in catalog.values()}
    result = CaptureResult()

    observation, order, titles = source.observation()
    candidates = []
    for feed_status, feed_order in (("open", order["open"]), ("fixed", order["fixed"])):
        for position, issue in enumerate(feed_order):
            title = targets.normalize_title(titles.get(issue, ""))
            crash_class = targets.crash_class(title)
            if crash_class is None or crash_class not in target_classes:
                continue
            if any(token.lower() in title.lower()
                   for token in config.capture.excluded_titles):
                continue
            if _recent_screen(screens, issue, now, rescreen_days):
                continue
            candidates.append((crash_priority(crash_class, 50 - min(position, 40)),
                               feed_status, position, issue, title))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))

    inspected = 0
    downloaded = 0
    for score, feed_status, _position, issue, feed_title in candidates:
        if inspected >= max_inspections or len(result.records) >= max_tasks:
            break
        if downloaded >= download_budget:
            _count(result.skipped, "download-budget")
            break
        inspected += 1
        result.inspected += 1
        try:
            bug = source.bug(issue)
            bug_html_assets = source.bug_html(issue)[1]
        except Exception as exc:  # noqa: BLE001 - upstream failures are screened
            result.screens.append(_screen_record(issue, "error", f"{type(exc).__name__}: {exc}", now))
            _count(result.skipped, "source-error")
            continue
        title = targets.normalize_title(bug.get("title") or feed_title)
        crash_class = targets.crash_class(title)
        crashes = select_crash(bug)
        if not crashes:
            result.screens.append(_screen_record(
                issue, "rejected", "no C reproducer / x86_64 crash record", now))
            _count(result.skipped, "no-c-reproducer")
            continue
        accepted = None
        reason = "no usable crash record"
        for crash in crashes:
            try:
                report_raw = source.text(crash["crash_report"],
                                         config.capture.report_max_bytes)
                config_raw = source.text(crash["kernel_config"],
                                         config.capture.config_max_bytes)
                repro_raw = source.text(crash["c_reproducer"],
                                        config.capture.repro_max_bytes)
            except Exception as exc:  # noqa: BLE001
                reason = f"cannot fetch material: {type(exc).__name__}"
                continue
            if not targets.repro_targets_x86_64(repro_raw):
                reason = "32-bit reproducer for an x86_64 build"
                continue
            target = targets.target_signatures(title, report_raw)
            if target is None:
                reason = "no deterministic target signature"
                continue
            matched = targets.match_build_assets(bug_html_assets, crash["kernel_commit"])
            if matched is None:
                reason = "no matched kernel/disk assets"
                continue
            title_key = _candidate_key(title)
            if title_key in known_titles:
                reason = "duplicate crash signature"
                break
            try:
                assets = {}
                for role, url in sorted(matched.items()):
                    meta = source.asset_meta(url)
                    if int(meta["size"]) > config.capture.asset_max_bytes:
                        raise ContractError(f"{role} asset exceeds the size cap")
                    assets[role] = _parse_asset(source, url, role, store, result.uploads)
                    downloaded += int(assets[role]["size"])
                    if downloaded > download_budget:
                        raise ContractError("download budget exceeded")
                texts = {
                    "report": _archive_text(source, crash["crash_report"], "report",
                                            config.capture.report_max_bytes,
                                            store, result.uploads),
                    "config": _archive_text(source, crash["kernel_config"], "config",
                                            config.capture.config_max_bytes,
                                            store, result.uploads),
                    "repro": _archive_text(source, crash["c_reproducer"], "repro",
                                           config.capture.repro_max_bytes,
                                           store, result.uploads),
                }
            except (ContractError, ArtifactError) as exc:
                reason = f"asset unavailable: {exc}"
                continue
            for asset in assets.values():
                asset["repo"] = config.storage.artifacts_repo
            tid = task_id_for(issue, crash["kernel_commit"])
            oracle = texts["repro"]
            uploads = result.uploads
            uploads[f"oracle/{tid}.c"] = uploads.pop(oracle["path"])
            oracle["path"] = f"oracle/{tid}.c"
            record = validate_task_record({
                "schema_version": "1.0",
                "task_id": tid,
                "issue": issue,
                "feed_status": feed_status,
                "arch": "x86_64",
                "kernel_commit": crash["kernel_commit"],
                "crash_class": crash_class,
                "crash_title": title,
                "target": {"kind": target[0], "required": list(target[1])},
                "priority": {
                    "score": crash_priority(crash_class,
                                            freshness_score(bug, feed_status, now)),
                    "class": crash_class,
                    "freshness": freshness_score(bug, feed_status, now),
                    "reasons": ["c-reproducer", "x86_64",
                                f"class:{crash_class}"],
                },
                "assets": assets,
                "texts": texts,
                "syzbot": {"issue": issue, "feed_status": feed_status,
                           "kernel_commit": crash["kernel_commit"],
                           "crash_time": crash.get("title")},
                "captured_at": utc(now.isoformat()),
            })
            accepted = record
            break
        if accepted is None:
            result.screens.append(_screen_record(issue, "rejected", reason, now))
            _count(result.skipped, reason.split(":", 1)[0][:40])
            continue
        known_titles.add(_candidate_key(accepted["crash_title"]))
        result.records.append(accepted)
        result.screens.append(_screen_record(
            issue, "captured", f"task {accepted['task_id']}", now,
            accepted["task_id"]))
    if not dry_run:
        for record in result.records:
            append_task(record, catalog_path)
        append_screens(result.screens, screen_path)
    return result


__all__ = ["CaptureResult", "capture", "crash_priority", "freshness_score",
           "select_crash"]
