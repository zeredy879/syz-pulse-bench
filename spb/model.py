"""Versioned data contracts for SyzPulseBench.

There are three persisted document types:

``observation``
    The result of reading the two syzbot feeds once.  It is an intermediate
    record; only the ``entries`` keys and the per-bug feed/commit facts are used.

``catalog``
    The immutable description of the rolling benchmark.  A catalog is addressed
    by ``catalog_id`` (the SHA-256 of its canonical payload), points at its
    parent catalog, and carries one record per task ever created together with a
    compact index of every syzbot bug already inspected.

``manifest``
    The SHA-256 index of the assets in one GitHub Release (the catalog and the
    task packages introduced by it).

A task package itself is a Harbor task directory; ``task_digest`` is the tree
digest (see :func:`spb.canonical.tree_digest`) of the files in that directory.
"""

from __future__ import annotations

import re

from .canonical import (
    ContractError,
    CATALOG_TAG_PREFIX,
    canonical,
    date_only,
    require,
    sha256_hex,
    stamp,
)

TASK_SCHEMA = 1
CATALOG_SCHEMA = 1
OBSERVATION_SCHEMA = 1
MANIFEST_SCHEMA = 1
BENCHMARK = "syzpulsebench"

FEEDS = ("open", "fixed")
FAMILIES = ("poc_repro",)
EVIDENCE_LEVELS = ("guided",)
STATES = ("active", "retired")

ASSET_HOST = "storage.googleapis.com"
ASSET_PREFIX = f"https://{ASSET_HOST}/syzbot-assets/"
BUG_ID_RE = re.compile(r"(?:extid|id):(?:[0-9a-f]{20}|[0-9a-f]{40})")
TASK_ID_RE = re.compile(r"spb-poc-[a-z0-9]+(?:-[a-z0-9]+)*-[0-9a-f]{8}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
MD5_RE = re.compile(r"[0-9a-f]{32}")
CATALOG_ID_RE = re.compile(CATALOG_TAG_PREFIX + r"[0-9a-f]{64}")
ASSET_URL_RE = re.compile(
    r"https://storage\.googleapis\.com/syzbot-assets/[a-z0-9]+/[A-Za-z0-9_.-]+"
)
PACKAGE_ASSET_RE = re.compile(r"spb-poc-[a-z0-9-]+-[0-9a-f]{8}\.tar\.gz")

SKIP_REASONS = (
    "no-c-reproducer",
    "no-crash-report",
    "no-kernel-config",
    "no-kernel-commit",
    "no-matched-assets",
    "not-x86_64",
    "excluded-crash-class",
    "no-target-signature",
    "report-leak",
    "asset-unavailable",
    "asset-changed",
    "asset-too-large",
    "asset-expiring",
    "stale-crash",
    "duplicate-crash-title",
    "source-schema-changed",
    "source-error",
    "package-invalid",
    "oracle-compile-error",
)

RETIRE_REASONS = ("asset-unavailable", "asset-changed", "superseded")


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _keys(value, expected):
    require(isinstance(value, dict) and set(value) == set(expected.split()),
            f"unexpected field set: {sorted(value) if isinstance(value, dict) else value}")


def _int(value, lower=0, upper=2**63):
    require(type(value) is int and lower <= value <= upper, f"invalid integer: {value!r}")
    return value


# ---------------------------------------------------------------------------
# Observation
# ---------------------------------------------------------------------------
def validate_observation(value, allow_empty=False):
    _keys(value, "schema_version observed_at entries")
    require(value["schema_version"] == OBSERVATION_SCHEMA, "unknown observation schema")
    stamp(value["observed_at"])
    entries = value["entries"]
    require(isinstance(entries, dict), "observation entries must be an object")
    if not allow_empty:
        require(bool(entries), "observation has no entries")
    counts = dict.fromkeys(FEEDS, 0)
    for extid, record in entries.items():
        require(matches(BUG_ID_RE, extid), f"invalid syzbot issue id: {extid!r}")
        _keys(record, "feed fix_commits")
        require(record["feed"] in FEEDS, "invalid feed name")
        counts[record["feed"]] += 1
        fixes = record["fix_commits"]
        require(isinstance(fixes, dict), "fix_commits must be an object")
        for revision, date in fixes.items():
            require(matches(COMMIT_RE, revision), "invalid fix commit hash")
            if date is not None:
                stamp(date)
    return counts


def make_observation(observed_at, entries):
    value = {"schema_version": OBSERVATION_SCHEMA, "observed_at": observed_at,
             "entries": entries}
    validate_observation(value)
    return value


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------
def validate_policy(value):
    _keys(value, "sources target_classes exclude_markers min_asset_life_days "
                 "min_open_last_crash_days arch create")
    require(isinstance(value["sources"], list) and value["sources"]
            and all(item in FEEDS for item in value["sources"]), "invalid source list")
    require(len(set(value["sources"])) == len(value["sources"]), "duplicate source")
    require(isinstance(value["target_classes"], list) and value["target_classes"]
            and all(isinstance(item, str) and item for item in value["target_classes"]),
            "invalid target class list")
    require(isinstance(value["exclude_markers"], list)
            and all(isinstance(item, str) and item for item in value["exclude_markers"]),
            "invalid exclude marker list")
    _int(value["min_asset_life_days"], 0, 365)
    _int(value["min_open_last_crash_days"], 0, 3650)
    require(value["arch"] == "x86_64", "unsupported build architecture")
    require(value["create"] == f"{BENCHMARK}/{TASK_SCHEMA}", "invalid creator identity")
    return value


def _validate_asset(value, name):
    _keys(value, "url size md5 generation")
    require(matches(ASSET_URL_RE, value["url"]), f"invalid {name} asset URL")
    _int(value["size"], 1, 2**34)
    require(matches(MD5_RE, value["md5"]), f"invalid {name} asset md5")
    require(isinstance(value["generation"], str) and 0 < len(value["generation"]) <= 40,
            f"invalid {name} asset generation")
    return value


def validate_task(value, allow_pending_release=False):
    _keys(value, "task_id family evidence state created_at retired_at retire_reason "
                 "dedupe_key task_digest package source target build expiry")
    require(matches(TASK_ID_RE, value["task_id"]), "invalid task id")
    require(value["family"] in FAMILIES, "invalid task family")
    require(value["evidence"] in EVIDENCE_LEVELS, "invalid evidence level")
    require(value["state"] in STATES, "invalid task state")
    stamp(value["created_at"])
    if value["state"] == "active":
        require(value["retired_at"] is None and value["retire_reason"] is None,
                "an active task cannot carry retirement metadata")
    else:
        stamp(value["retired_at"])
        require(value["retire_reason"] in RETIRE_REASONS, "invalid retire reason")
    require(isinstance(value["dedupe_key"], str) and 1 <= len(value["dedupe_key"]) <= 200,
            "invalid dedupe key")
    require(matches(SHA256_RE, value["task_digest"]), "invalid task digest")

    package = value["package"]
    _keys(package, "asset sha256 size release")
    require(matches(PACKAGE_ASSET_RE, package["asset"]), "invalid package asset name")
    require(package["asset"] == f"{value['task_id']}.tar.gz",
            "package asset name does not match task id")
    require(matches(SHA256_RE, package["sha256"]), "invalid package sha256")
    _int(package["size"], 1, 2**34)
    if allow_pending_release and package["release"] == "":
        pass
    else:
        require(matches(CATALOG_ID_RE, package["release"]),
                "invalid package release")

    source = value["source"]
    _keys(source, "origin issue crash_title kernel_commit syzkaller_commit feed_status "
                  "fix_time report_sha256 config_sha256 repro_sha256")
    require(source["origin"] == "syzbot", "invalid source origin")
    require(matches(BUG_ID_RE, source["issue"]), "invalid source issue id")
    require(isinstance(source["crash_title"], str) and 1 <= len(source["crash_title"]) <= 300,
            "invalid crash title")
    require(matches(COMMIT_RE, source["kernel_commit"]), "invalid kernel commit")
    require(source["syzkaller_commit"] is None
            or matches(COMMIT_RE, source["syzkaller_commit"]), "invalid syzkaller commit")
    require(source["feed_status"] in FEEDS, "invalid source feed status")
    if source["feed_status"] == "fixed":
        stamp(source["fix_time"])
    else:
        require(source["fix_time"] is None, "open bug cannot carry a fix time")
    for name in ("report_sha256", "config_sha256", "repro_sha256"):
        require(matches(SHA256_RE, source[name]), f"invalid {name}")

    target = value["target"]
    _keys(target, "kind required")
    require(isinstance(target["kind"], str) and 1 <= len(target["kind"]) <= 300,
            "invalid target kind")
    require(isinstance(target["required"], list) and target["required"]
            and all(isinstance(item, str) and 0 < len(item) <= 200
                    for item in target["required"]), "invalid target signature list")
    require(len(set(target["required"])) == len(target["required"]),
            "duplicate target signature")

    build = value["build"]
    _keys(build, "arch assets")
    require(build["arch"] == "x86_64", "invalid build architecture")
    _keys(build["assets"], "kernel disk")
    _validate_asset(build["assets"]["kernel"], "kernel")
    _validate_asset(build["assets"]["disk"], "disk")
    require(build["assets"]["kernel"]["url"] != build["assets"]["disk"]["url"],
            "kernel and disk assets must differ")

    if value["expiry"] is not None:
        date_only(value["expiry"])
    return value


def validate_catalog_payload(payload, allow_pending_release=False):
    _keys(payload, "schema_version benchmark parent created_at observation policy "
                   "counts tasks seen")
    require(payload["schema_version"] == CATALOG_SCHEMA, "unknown catalog schema")
    require(payload["benchmark"] == BENCHMARK, "wrong benchmark name")
    require(payload["parent"] is None or matches(CATALOG_ID_RE, payload["parent"]),
            "invalid parent catalog id")
    stamp(payload["created_at"])
    validate_observation(payload["observation"], allow_empty=True)
    validate_policy(payload["policy"])

    tasks = payload["tasks"]
    require(isinstance(tasks, dict), "catalog tasks must be an object")
    active = retired = 0
    dedupe = set()
    for task_id, task in tasks.items():
        require(task_id == task.get("task_id"), "task map key does not match task id")
        validate_task(task, allow_pending_release=allow_pending_release)
        require(task["dedupe_key"] not in dedupe, "duplicate dedupe key in catalog")
        dedupe.add(task["dedupe_key"])
        if task["state"] == "active":
            active += 1
        else:
            retired += 1

    seen = payload["seen"]
    require(isinstance(seen, dict), "catalog seen index must be an object")
    for extid, record in seen.items():
        require(matches(BUG_ID_RE, extid), "invalid seen issue id")
        _keys(record, "feed first_seen disposition reason")
        require(record["feed"] in FEEDS, "invalid seen feed")
        stamp(record["first_seen"])
        require(record["disposition"] in ("task", "skip"), "invalid seen disposition")
        require(isinstance(record["reason"], str) and len(record["reason"]) <= 120,
                "invalid seen reason")

    counts = payload["counts"]
    _keys(counts, "active retired seen")
    require(counts["active"] == active, "active count mismatch")
    require(counts["retired"] == retired, "retired count mismatch")
    require(counts["seen"] == len(seen), "seen count mismatch")
    for task in tasks.values():
        require(task["source"]["issue"] in seen, "task source is missing from seen index")
        require(seen[task["source"]["issue"]]["disposition"] == "task",
                "task source is not recorded as a task in seen index")
    return payload


def _release_blind_view(payload):
    """The catalog payload with every package release tag blanked.

    The release tag that stores a task package is the catalog id of the snapshot
    that introduced the task, so a catalog id cannot depend on those tags without
    becoming circular.  Blanking them keeps ``catalog_id`` a content address of
    the task set itself.
    """
    view = {key: value for key, value in payload.items()}
    tasks = {}
    for task_id, task in payload["tasks"].items():
        copy = dict(task)
        package = dict(copy["package"])
        package["release"] = ""
        copy["package"] = package
        tasks[task_id] = copy
    view["tasks"] = tasks
    return view


def catalog_id_for(payload):
    return CATALOG_TAG_PREFIX + sha256_hex(canonical(_release_blind_view(payload)))


def make_catalog(payload):
    """Finalize a catalog payload: fill release tags, add the id and validate."""
    finalize_catalog(payload, allow_pending_release=True)
    identifier = catalog_id_for(payload)
    for task in payload["tasks"].values():
        if task["package"]["release"] == "":
            task["package"]["release"] = identifier
    document = {"catalog_id": identifier, **payload}
    validate_catalog(document)
    return document


def validate_catalog(document):
    require(isinstance(document, dict) and "catalog_id" in document,
            "catalog is missing catalog_id")
    payload = {key: value for key, value in document.items() if key != "catalog_id"}
    validate_catalog_payload(payload)
    require(matches(CATALOG_ID_RE, document["catalog_id"]), "invalid catalog id")
    require(document["catalog_id"] == catalog_id_for(payload), "catalog id mismatch")
    return document


def empty_catalog_payload(created_at, observation, policy):
    return {
        "schema_version": CATALOG_SCHEMA,
        "benchmark": BENCHMARK,
        "parent": None,
        "created_at": created_at,
        "observation": observation,
        "policy": policy,
        "counts": {"active": 0, "retired": 0, "seen": 0},
        "tasks": {},
        "seen": {},
    }


def finalize_catalog(payload, allow_pending_release=False):
    """Recompute the counters of a catalog payload in place and validate it."""
    active = sum(1 for task in payload["tasks"].values() if task["state"] == "active")
    retired = len(payload["tasks"]) - active
    payload["counts"] = {"active": active, "retired": retired,
                         "seen": len(payload["seen"])}
    validate_catalog_payload(payload, allow_pending_release=allow_pending_release)
    return payload


# ---------------------------------------------------------------------------
# Release manifest
# ---------------------------------------------------------------------------
def validate_manifest(value):
    _keys(value, "schema_version kind catalog created_at assets")
    require(value["schema_version"] == MANIFEST_SCHEMA, "unknown manifest schema")
    require(value["kind"] == "catalog", "invalid manifest kind")
    require(matches(CATALOG_ID_RE, value["catalog"]), "invalid manifest catalog id")
    stamp(value["created_at"])
    assets = value["assets"]
    require(isinstance(assets, dict) and assets, "manifest has no assets")
    for name, record in assets.items():
        require(isinstance(name, str) and name and not name.startswith("/")
                and ".." not in name.split("/"), f"invalid asset name: {name!r}")
        _keys(record, "sha256 size")
        require(matches(SHA256_RE, record["sha256"]), "invalid asset sha256")
        _int(record["size"], 1, 2**34)
    require("catalog.json" in assets, "manifest does not index catalog.json")
    require("manifest.json" not in assets, "manifest must not index itself")
    return value


def validate_manifest_against_catalog(manifest, catalog_bytes):
    """Cross-check the catalog asset entry of a manifest against its bytes."""
    from .canonical import sha256_hex
    record = manifest["assets"]["catalog.json"]
    require(record["sha256"] == sha256_hex(catalog_bytes), "catalog.json digest mismatch")
    require(record["size"] == len(catalog_bytes), "catalog.json size mismatch")
    return manifest
