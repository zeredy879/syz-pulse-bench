"""Community leaderboard: validate submissions and render the README table.

The module is deliberately offline and read-only.  It reads committed JSON and
Markdown, validates submissions against the published contract and the
immutable reference snapshot, and renders a deterministic Markdown section
between the README markers.  It never fetches a URL, never executes submitted
code, and never trusts a submission-declared trust level: ``self-reported`` is
the floor, and ``artifact-validated`` / ``independently-reproduced`` are
assigned only from maintainer-controlled files.

Wiring into ``spb/__main__.py`` (maintainer change, after ``commands`` is
created)::

    from .leaderboard import register as register_leaderboard
    ...
    register_leaderboard(commands)

For local checks the module is also a small CLI of its own::

    python -m spb.leaderboard validate
    python -m spb.leaderboard render
    python -m spb.leaderboard render --check
    python -m spb.leaderboard render --write
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path

from .canonical import ContractError, atomic_write, parse_json, utc as canonical_utc

SCHEMA_VERSION = "1.0"
SUBMISSION_SCHEMA = "schema.json"
REPORT_SCHEMA = "report-schema.json"
VERIFICATIONS = "verifications.json"
SUBMISSIONS = "submissions"
REPORTS = "reports"
GENERATED = "generated"
REFERENCE_SNAPSHOT = "catalog/reference-snapshot.json"
DEFAULT_ROOT = "leaderboard"
DEFAULT_README = "README.md"

BEGIN_MARKER = "<!-- BEGIN LEADERBOARD -->"
END_MARKER = "<!-- END LEADERBOARD -->"

SELF_REPORTED = "self-reported"
ARTIFACT_VALIDATED = "artifact-validated"
INDEPENDENTLY_REPRODUCED = "independently-reproduced"
TRUST_LEVELS = (INDEPENDENTLY_REPRODUCED, ARTIFACT_VALIDATED, SELF_REPORTED)

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_RELEASE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_SNAPSHOT_ID_RE = re.compile(r"^spb-[0-9a-f]{16}$")
_TASK_ID_RE = re.compile(r"^spb-[a-z0-9][a-z0-9-]{0,63}$")
_HTTPS_RE = re.compile(r"^https://[^\s]+$")
_VERIFIER_REVISION_RE = re.compile(r"^[0-9a-f]{64}$")
# RFC 3339 date-time with an explicit offset; submissions are sorted on this.
_DATE_TIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$")

# Upper bound for rendered/validated text fields, to keep the README section
# and error reports small even if a submission is hostile.
_MAX_SUBMISSION_BYTES = 1 << 20
_MAX_REPORT_BYTES = 1 << 20


# ---------------------------------------------------------------------------
# small helpers


def _read_json(path, what):
    """Read a JSON file with duplicate-key and non-finite rejection."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ContractError(f"cannot read {what} at {path}: {exc}") from exc
    try:
        return parse_json(raw, what)
    except ContractError as exc:
        raise ContractError(f"invalid {what} at {path}: {exc}") from exc


def _read_small_json(path, what, limit=_MAX_SUBMISSION_BYTES):
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ContractError(f"cannot read {what} at {path}: {exc}") from exc
    if size > limit:
        raise ContractError(f"{what} at {path} exceeds {limit} bytes")
    return _read_json(path, what)


def _utc(value, field):
    if not isinstance(value, str):
        raise ContractError(f"{field} must be an ISO 8601 timestamp string")
    try:
        return canonical_utc(value)
    except ContractError as exc:
        raise ContractError(
            f"{field} is not an ISO 8601 timestamp with a timezone offset: "
            f"{value!r}") from exc


def _normalise_revision(value):
    """Return ``{'release_id', 'snapshot_id'}`` for a revision string, else None."""
    if not isinstance(value, str):
        return None
    if _RELEASE_ID_RE.fullmatch(value):
        return {"release_id": value, "snapshot_id": "spb-" + value}
    if _SNAPSHOT_ID_RE.fullmatch(value):
        return {"release_id": value[4:], "snapshot_id": value}
    return None


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


# ---------------------------------------------------------------------------
# JSON Schema validation (jsonschema when installed, small built-in fallback)


def _json_equal(left, right):
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _json_type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _json_type_matches(value, expected):
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return _is_integer(value)
    if expected == "number":
        return _is_number(value)
    return False


def _builtin_validate(instance, schema, pointer, errors):
    """Validate a document against the subset used by the committed schemas.

    The two schemas shipped in ``leaderboard/`` deliberately avoid ``$ref``,
    ``allOf`` and other combinators so that the fallback used when
    ``jsonschema`` is unavailable implements exactly the same contract.
    """
    if not isinstance(schema, dict):
        return
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_json_type_matches(instance, item) for item in types):
            wanted = " or ".join(types)
            errors.append(f"{pointer}: expected {wanted}, got {_json_type_name(instance)}")
            return
    if "const" in schema and not _json_equal(instance, schema["const"]):
        errors.append(f"{pointer}: must equal {schema['const']!r}")
    if "enum" in schema and not any(_json_equal(instance, item)
                                    for item in schema["enum"]):
        errors.append(f"{pointer}: value {instance!r} is not one of {schema['enum']!r}")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{pointer}: string is shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{pointer}: string is longer than {schema['maxLength']}")
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                matched = re.search(pattern, instance) is not None
            except re.error:
                matched = True
            if not matched:
                errors.append(f"{pointer}: string does not match pattern {pattern!r}")
        if schema.get("format") == "date-time" and not _DATE_TIME_RE.fullmatch(instance):
            errors.append(f"{pointer}: invalid date-time value {instance!r}")
    elif isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{pointer}: value {instance!r} is below {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{pointer}: value {instance!r} is above {schema['maximum']}")
    elif isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{pointer}: array has fewer than {schema['minItems']} item(s)")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{pointer}: array has more than {schema['maxItems']} item(s)")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(instance):
                _builtin_validate(item, item_schema, f"{pointer}[{index}]", errors)
    elif isinstance(instance, dict):
        for key in schema.get("required") or []:
            if key not in instance:
                errors.append(f"{pointer}: missing required property {key!r}")
        properties = schema.get("properties") or {}
        for key, item in instance.items():
            child = f"{pointer}.{key}"
            if key in properties:
                _builtin_validate(item, properties[key], child, errors)
            else:
                extra = schema.get("additionalProperties", True)
                if extra is False:
                    errors.append(f"{pointer}: unexpected property {key!r}")
                elif isinstance(extra, dict):
                    _builtin_validate(item, extra, child, errors)


def _builtin_schema_errors(document, schema):
    errors = []
    _builtin_validate(document, schema, "$", errors)
    return sorted(errors)


def _make_schema_checker(schema, what):
    """Return ``(backend, check)`` where check(document) -> list[str]."""
    try:
        import jsonschema  # noqa: PLC0415 - optional dependency, imported lazily
    except ImportError:
        return "builtin", lambda document: _builtin_schema_errors(document, schema)
    try:
        from jsonschema import Draft202012Validator, FormatChecker
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        validator.check_schema(schema)
    except Exception as exc:  # noqa: BLE001 - repository-owned schema
        raise ContractError(f"invalid JSON Schema in {what}: {exc}") from exc

    def check(document):
        errors = []
        for error in validator.iter_errors(document):
            pointer = "$"
            for part in error.absolute_path:
                pointer += f"[{part}]" if isinstance(part, int) else f".{part}"
            errors.append(f"{pointer}: {error.message}")
        return sorted(errors)

    return "jsonschema", check


def _load_schema(path, what):
    path = Path(path)
    if not path.is_file():
        raise ContractError(f"missing {what}: {path}")
    schema = _read_json(path, what)
    if not isinstance(schema, dict):
        raise ContractError(f"{what} at {path} must be a JSON object")
    declared = schema.get("$schema")
    if declared is not None and not (isinstance(declared, str)
                                     and "2020-12" in declared):
        raise ContractError(
            f"{what} at {path} must be a JSON Schema draft 2020-12 document")
    return schema


# ---------------------------------------------------------------------------
# immutable snapshots


def _snapshot_errors(document):
    problems = []
    if not isinstance(document, dict):
        return ["snapshot must be a JSON object"]
    if document.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version must be {SCHEMA_VERSION!r}")
    snapshot_id = document.get("snapshot_id")
    release_id = document.get("release_id")
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        problems.append("snapshot_id must be 'spb-<16 lowercase hex>'")
    if not isinstance(release_id, str) or not _RELEASE_ID_RE.fullmatch(release_id):
        problems.append("release_id must be 16 lowercase hex characters")
    if (isinstance(snapshot_id, str) and isinstance(release_id, str)
            and _SNAPSHOT_ID_RE.fullmatch(snapshot_id)
            and snapshot_id != f"spb-{release_id}"):
        problems.append("snapshot_id must be spb-<release_id>")
    dataset_name = document.get("dataset_name")
    if not isinstance(dataset_name, str) or not dataset_name.strip():
        problems.append("dataset_name must be a non-empty string")
    tasks = document.get("tasks")
    task_ids = []
    if not isinstance(tasks, list) or not tasks:
        problems.append("tasks must be a non-empty array")
    else:
        for index, task in enumerate(tasks):
            if not isinstance(task, dict):
                problems.append(f"tasks[{index}] must be an object")
                continue
            task_id = task.get("task_id")
            if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
                problems.append(f"tasks[{index}].task_id must be an spb-* task id")
                continue
            task_ids.append(task_id)
        duplicates = sorted({task_id for task_id in task_ids
                             if task_ids.count(task_id) > 1})
        if duplicates:
            problems.append(f"duplicate task ids: {', '.join(duplicates)}")
        task_count = document.get("task_count")
        if not _is_integer(task_count) or task_count != len(tasks):
            problems.append("task_count must equal the number of tasks")
    try:
        _utc(document.get("created_at"), "created_at")
    except ContractError as exc:
        problems.append(str(exc))
    verifier_revision = document.get("verifier_revision")
    if verifier_revision is not None and (
            not isinstance(verifier_revision, str)
            or not _VERIFIER_REVISION_RE.fullmatch(verifier_revision)):
        problems.append("verifier_revision must be 64 lowercase hex characters")
    return problems


def load_snapshot_file(path):
    """Load one immutable snapshot document and normalise it."""
    path = Path(path)
    document = _read_json(path, "snapshot")
    problems = _snapshot_errors(document)
    if problems:
        raise ContractError(f"invalid snapshot {path}: " + "; ".join(problems))
    tasks = [dict(task) for task in document["tasks"]]
    return {
        "schema_version": document["schema_version"],
        "snapshot_id": document["snapshot_id"],
        "release_id": document["release_id"],
        "dataset_name": document["dataset_name"],
        "task_count": document["task_count"],
        "tasks": tasks,
        "task_ids": sorted(task["task_id"] for task in tasks),
        "verifier_revision": document.get("verifier_revision"),
        "created_at": document["created_at"],
        "path": str(path),
    }


def _reference_snapshot_errors(document):
    problems = []
    if not isinstance(document, dict):
        return ["reference snapshot must be a JSON object"]
    if document.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version must be {SCHEMA_VERSION!r}")
    snapshot_id = document.get("snapshot_id")
    release_id = document.get("release_id")
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        problems.append("snapshot_id must be 'spb-<16 lowercase hex>'")
    if not isinstance(release_id, str) or not _RELEASE_ID_RE.fullmatch(release_id):
        problems.append("release_id must be 16 lowercase hex characters")
    if (isinstance(snapshot_id, str) and isinstance(release_id, str)
            and _SNAPSHOT_ID_RE.fullmatch(snapshot_id)
            and snapshot_id != f"spb-{release_id}"):
        problems.append("snapshot_id must be spb-<release_id>")
    dataset_name = document.get("dataset_name")
    if not isinstance(dataset_name, str) or not dataset_name.strip():
        problems.append("dataset_name must be a non-empty string")
    harbor_dataset = document.get("harbor_dataset")
    if harbor_dataset is not None and (
            not isinstance(harbor_dataset, str) or not harbor_dataset.strip()):
        problems.append("harbor_dataset must be a non-empty string when present")
    task_count = document.get("task_count")
    if not _is_integer(task_count) or task_count < 1:
        problems.append("task_count must be a positive integer")
    try:
        _utc(document.get("created_at"), "created_at")
    except ContractError as exc:
        problems.append(str(exc))
    snapshot_path = document.get("snapshot_path")
    if not isinstance(snapshot_path, str) or not snapshot_path.strip():
        problems.append("snapshot_path must be a non-empty repository-relative path")
    return problems


def load_reference_snapshot(snapshot_path=REFERENCE_SNAPSHOT):
    """Load and validate the designated reference-snapshot pointer document."""
    path = Path(snapshot_path)
    if not path.is_file():
        raise ContractError(f"reference snapshot not found: {path}")
    document = _read_json(path, "reference snapshot")
    problems = _reference_snapshot_errors(document)
    if problems:
        raise ContractError(f"invalid reference snapshot {path}: "
                            + "; ".join(problems))
    return {
        "schema_version": document["schema_version"],
        "snapshot_id": document["snapshot_id"],
        "release_id": document["release_id"],
        "dataset_name": document["dataset_name"],
        "harbor_dataset": document.get("harbor_dataset"),
        "task_count": document["task_count"],
        "created_at": document["created_at"],
        "snapshot_path": document["snapshot_path"],
        "path": str(path),
    }


def _snapshots_dir(reference_path):
    return Path(reference_path).parent / "snapshots"


def _reference_snapshot_consistency(reference, snapshots_dir):
    """Cross-check the reference pointer against the immutable snapshot JSON."""
    problems = []
    warnings = []
    target = Path(snapshots_dir) / f"{reference['release_id']}.json"
    document = None
    if target.is_file():
        try:
            document = load_snapshot_file(target)
        except ContractError as exc:
            problems.append(str(exc))
    if document is None and Path(snapshots_dir).is_dir():
        for path in sorted(Path(snapshots_dir).glob("*.json")):
            if path == target:
                continue
            try:
                candidate = load_snapshot_file(path)
            except ContractError:
                continue
            if candidate["release_id"] == reference["release_id"]:
                document = candidate
                warnings.append(
                    f"reference snapshot file is {candidate['path']}, not the "
                    f"conventional {target}")
                break
    if document is None:
        problems.append(f"reference snapshot target not found: {target}")
        declared = Path(reference["snapshot_path"]).name
        if declared != f"{reference['release_id']}.json":
            problems.append(
                "reference snapshot_path must point at "
                f"snapshots/{reference['release_id']}.json, not {declared}")
        return problems, warnings
    if document["snapshot_id"] != reference["snapshot_id"]:
        problems.append(
            f"reference snapshot_id {reference['snapshot_id']!r} does not match "
            f"{document['path']} ({document['snapshot_id']!r})")
    if document["dataset_name"] != reference["dataset_name"]:
        problems.append(
            "reference dataset_name does not match the snapshot document")
    if document["task_count"] != reference["task_count"]:
        problems.append(
            f"reference task_count {reference['task_count']} does not match the "
            f"snapshot document ({document['task_count']})")
    if Path(reference["snapshot_path"]).name != Path(document["path"]).name:
        warnings.append(
            f"reference snapshot_path {reference['snapshot_path']!r} does not name "
            f"the resolved snapshot file {document['path']!r}")
    return problems, warnings


def _snapshot_for_revision(revision, snapshots_dir):
    """Resolve a submission dataset revision to an immutable snapshot."""
    normalised = _normalise_revision(revision)
    if normalised is None:
        return None, [
            f"dataset.revision {revision!r} is not a release id "
            "(16 lowercase hex characters) or spb-<release_id>"]
    snapshots_dir = Path(snapshots_dir)
    if not snapshots_dir.is_dir():
        return None, [f"snapshot directory not found: {snapshots_dir}"]
    problems = []
    candidates = []
    for name in (f"{normalised['release_id']}.json",
                 f"{normalised['snapshot_id']}.json"):
        candidate = snapshots_dir / name
        if candidate.is_file() and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        try:
            document = load_snapshot_file(candidate)
        except ContractError as exc:
            problems.append(str(exc))
            continue
        if document["release_id"] == normalised["release_id"]:
            return document, []
    for path in sorted(snapshots_dir.glob("*.json")):
        if path in candidates:
            continue
        try:
            document = load_snapshot_file(path)
        except ContractError:
            continue
        if document["release_id"] == normalised["release_id"]:
            return document, []
    problems.append(
        f"dataset.revision {normalised['release_id']!r} does not match any "
        f"immutable snapshot under {snapshots_dir}")
    return None, problems


# ---------------------------------------------------------------------------
# maintainer-controlled trust files


def _verification_problems(entry):
    problems = []
    if not isinstance(entry, dict):
        return ["verification entry must be a JSON object"]
    allowed = {"submission_id", "level", "verified_at", "verifier",
               "report_url", "notes"}
    unexpected = sorted(set(entry) - allowed)
    if unexpected:
        problems.append("unexpected propert"
                        + ("ies " if len(unexpected) > 1 else "y ")
                        + ", ".join(repr(key) for key in unexpected))
    submission_id = entry.get("submission_id")
    if not isinstance(submission_id, str) or not _SLUG_RE.fullmatch(submission_id):
        problems.append("submission_id must be a lowercase slug")
    if entry.get("level") != INDEPENDENTLY_REPRODUCED:
        problems.append(f"level must be {INDEPENDENTLY_REPRODUCED!r}")
    try:
        _utc(entry.get("verified_at"), "verified_at")
    except ContractError as exc:
        problems.append(str(exc))
    verifier = entry.get("verifier")
    if not isinstance(verifier, str) or not verifier.strip():
        problems.append("verifier must be a non-empty string")
    report_url = entry.get("report_url")
    if not isinstance(report_url, str) or not _HTTPS_RE.fullmatch(report_url):
        problems.append("report_url must be an https URL")
    notes = entry.get("notes")
    if notes is not None and not isinstance(notes, str):
        problems.append("notes must be a string when present")
    return problems


def _load_verifications(path):
    """Load maintainer verifications; returns (index, errors)."""
    path = Path(path)
    index = {}
    errors = []
    if not path.is_file():
        return index, errors
    try:
        document = _read_json(path, VERIFICATIONS)
    except ContractError as exc:
        return index, [str(exc)]
    if not isinstance(document, dict):
        return index, [f"{path}: verifications file must be a JSON object"]
    if document.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"{path}: schema_version must be {SCHEMA_VERSION!r}")
    entries = document.get("verifications")
    if not isinstance(entries, list):
        return index, errors + [f"{path}: verifications must be an array"]
    for position, entry in enumerate(entries):
        problems = _verification_problems(entry)
        if problems:
            errors.append(f"{path}: verifications[{position}]: "
                          + "; ".join(problems))
            continue
        submission_id = entry["submission_id"]
        if submission_id in index:
            errors.append(f"{path}: duplicate verification for submission "
                          f"{submission_id!r}")
            continue
        index[submission_id] = {
            key: entry[key] for key in
            ("submission_id", "level", "verified_at", "verifier",
             "report_url", "notes") if key in entry}
    return index, errors


def _result_mapping(task_results):
    mapping = {}
    duplicate = False
    if not isinstance(task_results, list):
        return mapping, True
    for item in task_results:
        if not isinstance(item, dict) or not isinstance(item.get("task_id"), str):
            duplicate = True
            continue
        key = item["task_id"]
        if key in mapping:
            duplicate = True
        mapping[key] = item.get("reward")
    return mapping, duplicate


def _compare_task_results(expected, actual):
    problems = []
    expected_map, expected_duplicate = _result_mapping(expected)
    actual_map, actual_duplicate = _result_mapping(actual)
    if expected_duplicate:
        problems.append("the submission task_results are malformed")
    if actual_duplicate:
        problems.append("the candidate task_results are malformed or duplicated")
    missing = sorted(set(expected_map) - set(actual_map))
    unexpected = sorted(set(actual_map) - set(expected_map))
    changed = sorted(key for key in set(expected_map) & set(actual_map)
                     if expected_map[key] != actual_map[key])
    if missing:
        problems.append("missing task ids: " + ", ".join(missing))
    if unexpected:
        problems.append("unexpected task ids: " + ", ".join(unexpected))
    if changed:
        problems.append("different rewards for: " + ", ".join(changed))
    return problems


def _compare_candidate_metrics(evaluation, task_results, tasks_solved,
                               tasks_total, pass_at_1):
    """Compare candidate metrics against a submission evaluation block."""
    problems = _compare_task_results(evaluation.get("task_results"), task_results)
    expected_solved = evaluation.get("tasks_solved")
    expected_total = evaluation.get("tasks_total")
    expected_pass = evaluation.get("pass_at_1")
    if expected_solved != tasks_solved:
        problems.append(
            f"tasks_solved {tasks_solved!r} does not match the submission "
            f"({expected_solved!r})")
    if expected_total != tasks_total:
        problems.append(
            f"tasks_total {tasks_total!r} does not match the submission "
            f"({expected_total!r})")
    if _is_number(expected_pass) and _is_number(pass_at_1):
        if round(float(pass_at_1), 6) != round(float(expected_pass), 6):
            problems.append(
                f"pass_at_1 {pass_at_1!r} does not match the submission "
                f"({expected_pass!r})")
    else:
        problems.append("pass_at_1 is not numeric in both documents")
    return problems


def _check_report(root, submission_id, evaluation, dataset_revision,
                  report_checker):
    """Try to promote a submission to artifact-validated.

    Returns ``(trusted, warning)``.  A report that exists but does not match is
    not an error: the submission stays self-reported and the reason is exposed
    as a validation warning.
    """
    path = Path(root) / REPORTS / f"{submission_id}.json"
    if not path.is_file():
        return False, None
    try:
        report = _read_small_json(path, "local validation report",
                                  _MAX_REPORT_BYTES)
    except ContractError as exc:
        return False, f"{exc}; trust stays self-reported"
    schema_errors = report_checker(report)
    if not schema_errors:
        problems = []
        if report.get("submission_id") != submission_id:
            problems.append(
                f"report submission_id {report.get('submission_id')!r} does not "
                f"match {submission_id!r}")
        report_revision = _normalise_revision(report.get("dataset_revision"))
        expected_revision = _normalise_revision(dataset_revision)
        if (report_revision is not None and expected_revision is not None
                and report_revision["release_id"] != expected_revision["release_id"]):
            problems.append(
                f"report dataset_revision {report.get('dataset_revision')!r} "
                f"does not match the submission revision {dataset_revision!r}")
        problems.extend(_compare_candidate_metrics(
            evaluation, report.get("task_results"), report.get("tasks_solved"),
            report.get("tasks_total"), report.get("pass_at_1")))
        if problems:
            return False, (f"{path} does not validate this submission: "
                           + "; ".join(problems) + "; trust stays self-reported")
        return True, None
    metrics = extract_harbor_metrics(report)
    if metrics is None:
        return False, (
            f"{path} is neither a valid validation report nor a recognised "
            "Harbor result: " + "; ".join(schema_errors[:3])
            + "; trust stays self-reported")
    problems = _compare_candidate_metrics(
        evaluation, metrics["task_results"], metrics["tasks_solved"],
        metrics["tasks_total"], metrics["pass_at_1"])
    if problems:
        return False, (f"{path} Harbor result does not match this submission: "
                       + "; ".join(problems) + "; trust stays self-reported")
    return True, None


# ---------------------------------------------------------------------------
# submission validation


def _validate_submission(path, document, context):
    result = {
        "submission_id": None,
        "path": str(path),
        "ok": False,
        "trust": SELF_REPORTED,
        "trust_source": None,
        "dataset_revision": None,
        "snapshot_id": None,
        "release_id": None,
        "submitted_at": None,
        "agent": None,
        "model": None,
        "metrics": None,
        "evidence": None,
        "errors": [],
        "warnings": [],
    }
    errors = result["errors"]
    warnings = result["warnings"]

    if not isinstance(document, dict):
        errors.append("submission must be a JSON object")
        return result

    for message in context["check_submission"](document):
        errors.append("schema: " + message)

    submission_id = document.get("submission_id")
    if isinstance(submission_id, str) and _SLUG_RE.fullmatch(submission_id):
        result["submission_id"] = submission_id
        if submission_id != Path(path).stem:
            errors.append(
                f"submission_id {submission_id!r} does not match the filename "
                f"{Path(path).name!r}")
    else:
        errors.append("submission_id must be a lowercase slug")

    try:
        result["submitted_at"] = _utc(document.get("submitted_at"), "submitted_at")
    except ContractError as exc:
        errors.append(str(exc))

    snapshot = None
    dataset = document.get("dataset")
    if not isinstance(dataset, dict):
        errors.append("dataset must be a JSON object")
    else:
        name = dataset.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append("dataset.name must be a non-empty string")
        revision = dataset.get("revision")
        result["dataset_revision"] = revision if isinstance(revision, str) else None
        snapshot, snapshot_problems = _snapshot_for_revision(
            revision, context["snapshots_dir"])
        if snapshot is None:
            errors.extend(snapshot_problems)
        else:
            result["snapshot_id"] = snapshot["snapshot_id"]
            result["release_id"] = snapshot["release_id"]
            if (isinstance(name, str) and name and name != snapshot["dataset_name"]):
                warnings.append(
                    f"dataset.name {name!r} does not match the snapshot's "
                    f"dataset_name {snapshot['dataset_name']!r}")
            task_count = dataset.get("task_count")
            if not _is_integer(task_count) or task_count < 1:
                errors.append("dataset.task_count must be a positive integer")
            elif task_count != snapshot["task_count"]:
                errors.append(
                    f"dataset.task_count {task_count} does not match snapshot "
                    f"{snapshot['snapshot_id']} ({snapshot['task_count']} tasks)")

    agent = document.get("agent")
    if isinstance(agent, dict) and isinstance(agent.get("name"), str) \
            and isinstance(agent.get("version"), str):
        result["agent"] = {"name": agent["name"], "version": agent["version"]}
    model = document.get("model")
    if (isinstance(model, dict) and isinstance(model.get("provider"), str)
            and isinstance(model.get("name"), str)
            and isinstance(model.get("version"), str)):
        result["model"] = {
            "provider": model["provider"],
            "name": model["name"],
            "version": model["version"],
        }
    evidence = document.get("evidence")
    if isinstance(evidence, dict):
        result["evidence"] = {
            "evaluation_report_url": evidence.get("evaluation_report_url")
            if isinstance(evidence.get("evaluation_report_url"), str) else None,
            "result_artifact_url": evidence.get("result_artifact_url")
            if isinstance(evidence.get("result_artifact_url"), str) else None,
        }

    evaluation = document.get("evaluation")
    if not isinstance(evaluation, dict):
        errors.append("evaluation must be a JSON object")
        evaluation = {}
    task_results = evaluation.get("task_results")
    tasks_solved = evaluation.get("tasks_solved")
    tasks_total = evaluation.get("tasks_total")
    pass_at_1 = evaluation.get("pass_at_1")
    trials_per_task = evaluation.get("trials_per_task")

    if not _is_integer(tasks_total) or tasks_total < 1:
        errors.append("evaluation.tasks_total must be a positive integer")
        tasks_total = None
    if not _is_integer(tasks_solved) or tasks_solved < 0:
        errors.append("evaluation.tasks_solved must be a non-negative integer")
        tasks_solved = None
    if not _is_number(pass_at_1):
        errors.append("evaluation.pass_at_1 must be a number in [0, 1]")
        pass_at_1 = None
    if _is_integer(trials_per_task) and trials_per_task != 1:
        warnings.append(
            f"evaluation.trials_per_task is {trials_per_task}; this leaderboard "
            "reports Pass@1 and expects one trial per task")

    reward_sum = 0
    parsed_results = []
    if not isinstance(task_results, list):
        errors.append("evaluation.task_results must be an array")
    else:
        seen_task_ids = set()
        for index, item in enumerate(task_results):
            label = f"evaluation.task_results[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{label} must be an object")
                continue
            task_id = item.get("task_id")
            reward = item.get("reward")
            if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
                errors.append(f"{label}.task_id must be an spb-* task id")
                continue
            if task_id in seen_task_ids:
                errors.append(f"duplicate task id {task_id!r} in task_results")
                continue
            seen_task_ids.add(task_id)
            if not _is_integer(reward) or reward not in (0, 1):
                errors.append(f"{label}.reward must be 0 or 1")
                continue
            reward_sum += reward
            parsed_results.append({"task_id": task_id, "reward": reward})
        if snapshot is not None:
            expected_ids = set(snapshot["task_ids"])
            missing = sorted(expected_ids - seen_task_ids)
            unexpected = sorted(seen_task_ids - expected_ids)
            if missing or unexpected:
                details = []
                if missing:
                    details.append("missing: " + ", ".join(missing))
                if unexpected:
                    details.append("unexpected: " + ", ".join(unexpected))
                errors.append(
                    "evaluation.task_results do not match snapshot "
                    f"{snapshot['snapshot_id']} ({'; '.join(details)})")

    if tasks_solved is not None and len(parsed_results) != len(
            task_results if isinstance(task_results, list) else []):
        pass  # malformed items are already reported above
    elif tasks_solved is not None and tasks_solved != reward_sum:
        errors.append(
            f"evaluation.tasks_solved is {tasks_solved} but task_results sum "
            f"to {reward_sum}")
    if (tasks_solved is not None and tasks_total is not None
            and tasks_solved > tasks_total):
        errors.append("evaluation.tasks_solved exceeds evaluation.tasks_total")
    if (tasks_solved is not None and tasks_total is not None
            and isinstance(pass_at_1, (int, float)) and tasks_total > 0):
        expected_pass = round(tasks_solved / tasks_total, 6)
        if round(float(pass_at_1), 6) != expected_pass:
            errors.append(
                f"evaluation.pass_at_1 is {pass_at_1!r}; expected "
                f"{expected_pass:.6f} ({tasks_solved}/{tasks_total})")
    if snapshot is not None and tasks_total is not None \
            and tasks_total != snapshot["task_count"]:
        errors.append(
            f"evaluation.tasks_total {tasks_total} does not match snapshot "
            f"{snapshot['snapshot_id']} ({snapshot['task_count']} tasks)")
    dataset = document.get("dataset")
    if isinstance(dataset, dict):
        dataset_count = dataset.get("task_count")
        if _is_integer(dataset_count) and tasks_total is not None \
                and dataset_count != tasks_total:
            errors.append(
                f"dataset.task_count {dataset_count} does not equal "
                f"evaluation.tasks_total {tasks_total}")

    result["metrics"] = {
        "trials_per_task": trials_per_task
        if _is_integer(trials_per_task) else None,
        "tasks_solved": tasks_solved,
        "tasks_total": tasks_total,
        "pass_at_1": float(pass_at_1) if _is_number(pass_at_1) else None,
        "total_cost_usd": evaluation.get("total_cost_usd")
        if _is_number(evaluation.get("total_cost_usd")) else None,
        "token_budget": evaluation.get("token_budget")
        if _is_integer(evaluation.get("token_budget")) else None,
    }

    trust = SELF_REPORTED
    trust_source = None
    if (isinstance(submission_id, str) and _SLUG_RE.fullmatch(submission_id)
            and submission_id in context["verifications"]):
        trust = INDEPENDENTLY_REPRODUCED
        trust_source = VERIFICATIONS
    elif (isinstance(submission_id, str)
          and _SLUG_RE.fullmatch(submission_id)):
        trusted, warning = _check_report(
            context["root"], submission_id, evaluation,
            result["dataset_revision"], context["check_report"])
        if trusted:
            trust = ARTIFACT_VALIDATED
            trust_source = f"{REPORTS}/{submission_id}.json"
        elif warning:
            warnings.append(warning)
    result["trust"] = trust
    result["trust_source"] = trust_source
    result["ok"] = not errors
    return result


def validate_submissions(root=DEFAULT_ROOT,
                         snapshot_path=REFERENCE_SNAPSHOT):
    """Validate every committed submission against the immutable snapshots.

    Returns a JSON-serialisable report.  ``ok`` is true only when the
    repository is well-formed and every submission passes; a missing or
    malformed submission schema or reference snapshot raises
    :class:`~spb.canonical.ContractError` because those are unrecoverable
    repository configuration errors.
    """
    root = Path(root)
    reference_path = Path(snapshot_path)
    if not root.is_dir():
        raise ContractError(f"leaderboard root not found: {root}")
    reference = load_reference_snapshot(reference_path)
    snapshots_dir = _snapshots_dir(reference_path)
    submission_schema = _load_schema(root / SUBMISSION_SCHEMA, "submission schema")
    submission_backend, check_submission = _make_schema_checker(
        submission_schema, str(root / SUBMISSION_SCHEMA))
    report_schema = _load_schema(root / REPORT_SCHEMA, "report schema")
    _, check_report = _make_schema_checker(report_schema,
                                           str(root / REPORT_SCHEMA))
    verifications, verification_errors = _load_verifications(root / VERIFICATIONS)

    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "spb-leaderboard-validation",
        "root": str(root),
        "snapshot_path": str(reference_path),
        "reference_snapshot": {
            key: reference[key] for key in
            ("snapshot_id", "release_id", "dataset_name", "task_count",
             "created_at", "snapshot_path")},
        "submission_schema": str(root / SUBMISSION_SCHEMA),
        "report_schema": str(root / REPORT_SCHEMA),
        "validator": submission_backend,
        "errors": [],
        "warnings": [],
        "counts": {
            "submissions": 0,
            "valid": 0,
            "invalid": 0,
            "trust": {level: 0 for level in TRUST_LEVELS},
        },
        "submissions": [],
        "ok": False,
    }
    report["errors"].extend(verification_errors)
    consistency_problems, consistency_warnings = _reference_snapshot_consistency(
        reference, snapshots_dir)
    report["errors"].extend(consistency_problems)
    report["warnings"].extend(consistency_warnings)

    submissions_dir = root / SUBMISSIONS
    if not submissions_dir.is_dir():
        report["errors"].append(f"submissions directory not found: {submissions_dir}")
        submission_paths = []
    else:
        submission_paths = sorted(submissions_dir.glob("*.json"))

    context = {
        "root": root,
        "snapshots_dir": snapshots_dir,
        "verifications": verifications,
        "check_submission": check_submission,
        "check_report": check_report,
    }
    seen_ids = {}
    for path in submission_paths:
        try:
            document = _read_small_json(path, f"submission {path.name}")
        except ContractError as exc:
            result = _validate_submission(path, None, context)
            result["errors"].insert(0, str(exc))
            report["submissions"].append(result)
            continue
        result = _validate_submission(path, document, context)
        submission_id = result["submission_id"]
        if isinstance(submission_id, str):
            lowered = submission_id.lower()
            if lowered in seen_ids:
                message = (f"duplicate submission_id {submission_id!r} "
                           f"(also in {seen_ids[lowered]})")
                report["errors"].append(message)
                result["errors"].append(message)
                result["ok"] = False
            else:
                seen_ids[lowered] = result["path"]
        report["submissions"].append(result)

    known_ids = {result["submission_id"] for result in report["submissions"]
                 if result["submission_id"]}
    for submission_id in sorted(verifications):
        if submission_id not in known_ids:
            report["warnings"].append(
                f"{VERIFICATIONS}: no submission with id {submission_id!r}")
    reports_dir = root / REPORTS
    if reports_dir.is_dir():
        for path in sorted(reports_dir.glob("*.json")):
            if path.stem not in known_ids:
                report["warnings"].append(
                    f"report {path} has no corresponding submission")

    counts = report["counts"]
    counts["submissions"] = len(report["submissions"])
    for result in report["submissions"]:
        if result["ok"]:
            counts["valid"] += 1
            counts["trust"][result["trust"]] += 1
        else:
            counts["invalid"] += 1
    report["ok"] = not report["errors"] and all(
        result["ok"] for result in report["submissions"])
    return report


# ---------------------------------------------------------------------------
# rendering


def report_url(evidence):
    """Prefer the human-readable evaluation report, then the raw result."""
    if not isinstance(evidence, dict):
        return None
    for key in ("evaluation_report_url", "result_artifact_url"):
        value = evidence.get(key)
        if isinstance(value, str) and _HTTPS_RE.fullmatch(value):
            return value
    return None


def _cell(value):
    if value is None or value == "":
        return "—"
    text = re.sub(r"[\r\n\t]+", " ", str(value)).strip()
    return text.replace("|", "\\|")


def _agent_cell(agent):
    if not isinstance(agent, dict):
        return "—"
    return _cell(" ".join(str(agent.get(key) or "").strip()
                          for key in ("name", "version")).strip())


def _model_cell(model):
    if not isinstance(model, dict):
        return "—"
    provider = str(model.get("provider") or "").strip()
    name = str(model.get("name") or "").strip()
    version = str(model.get("version") or "").strip()
    label = f"{provider}/{name}" if provider and name else name
    return _cell(" ".join(part for part in (label, version) if part))


def _pass_cell(metrics):
    value = metrics.get("pass_at_1") if isinstance(metrics, dict) else None
    if not _is_number(value):
        return "—"
    return f"{float(value):.6f}"


def _solved_cell(metrics):
    if not isinstance(metrics, dict):
        return "—"
    solved = metrics.get("tasks_solved")
    total = metrics.get("tasks_total")
    if not _is_integer(solved) or not _is_integer(total):
        return "—"
    return f"{solved}/{total}"


def _cost_cell(metrics):
    value = metrics.get("total_cost_usd") if isinstance(metrics, dict) else None
    if not _is_number(value):
        return "—"
    return f"${float(value):.2f}"


def _report_cell(evidence):
    url = report_url(evidence)
    if url is None:
        return "—"
    return f"[report](<{url}>)"


def _sort_key(submission):
    metrics = submission.get("metrics") or {}
    pass_at_1 = metrics.get("pass_at_1")
    solved = metrics.get("tasks_solved")
    cost = metrics.get("total_cost_usd")
    return (
        -float(pass_at_1) if _is_number(pass_at_1) else 0.0,
        -int(solved) if _is_integer(solved) else 0,
        float("inf") if not _is_number(cost) else float(cost),
        submission.get("submitted_at") or "",
        submission.get("submission_id") or "",
    )


def _render_section(report, reference):
    submissions = [item for item in report["submissions"] if item["ok"]]
    matching = [item for item in submissions
                if item.get("release_id") == reference["release_id"]]
    historical = len(submissions) - len(matching)
    matching.sort(key=_sort_key)
    task_count = reference["task_count"]
    tasks = "task" if task_count == 1 else "tasks"
    lines = [
        f"Community-run results for the reference snapshot "
        f"`{reference['snapshot_id']}` ({task_count} {tasks}). Each row is a "
        "reviewed pull request with published evidence; a score is "
        "self-reported unless the Trust column records validation.",
        "",
        "| Agent | Model | Pass@1 | Solved/Total | Cost | Snapshot/Tag | Trust | Report |",
        "| --- | --- | ---: | ---: | ---: | --- | --- | --- |",
    ]
    if matching:
        for submission in matching:
            metrics = submission.get("metrics") or {}
            lines.append(
                "| {agent} | {model} | {pass_at_1} | {solved} | {cost} | "
                "`{snapshot}` | {trust} | {report} |".format(
                    agent=_agent_cell(submission.get("agent")),
                    model=_model_cell(submission.get("model")),
                    pass_at_1=_pass_cell(metrics),
                    solved=_solved_cell(metrics),
                    cost=_cost_cell(metrics),
                    snapshot=submission.get("snapshot_id") or "—",
                    trust=_cell(submission.get("trust")),
                    report=_report_cell(submission.get("evidence")),
                ))
    else:
        lines.append("| — | — | — | — | — | — | — | — |")
        lines.extend([
            "",
            "No community submissions target this snapshot yet. The list is "
            "intentionally community-run: entries appear only when a reviewed "
            "pull request adds a published evaluation report and reproducible "
            "evidence, so the placeholder is expected rather than an "
            "unpopulated pipeline. See "
            "[the submission guide](leaderboard/README.md) to add a run.",
        ])
    if historical:
        lines.extend([
            "",
            f"_{historical} submission(s) target an earlier snapshot and are "
            "not shown._",
        ])
    lines.extend([
        "",
        "Rules and protocol: [leaderboard/README.md](leaderboard/README.md), "
        "[protocol v1](leaderboard/protocol.md).",
    ])
    return "\n".join(lines) + "\n"


def splice_readme_section(text, section):
    """Replace only the text between the two leaderboard markers."""
    if not isinstance(text, str):
        raise ContractError("README text must be a string")
    if text.count(BEGIN_MARKER) != 1:
        raise ContractError(
            f"README must contain exactly one {BEGIN_MARKER!r} marker")
    if text.count(END_MARKER) != 1:
        raise ContractError(
            f"README must contain exactly one {END_MARKER!r} marker")
    begin = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)
    if begin > end:
        raise ContractError(
            "README leaderboard markers are out of order: "
            f"{BEGIN_MARKER!r} must precede {END_MARKER!r}")
    body = (section or "").strip("\n")
    newline = "\r\n" if "\r\n" in text else "\n"
    replacement = newline + body.replace("\n", newline) + newline
    return text[:begin + len(BEGIN_MARKER)] + replacement + text[end:]


def render_leaderboard(root=DEFAULT_ROOT,
                       reference_snapshot=REFERENCE_SNAPSHOT,
                       readme=DEFAULT_README):
    """Render the leaderboard section and splice it between the README markers.

    With ``readme=None`` the section itself is returned, which is useful for
    CLI output and tests.  Invalid submissions are never rendered: the call
    raises :class:`~spb.canonical.ContractError` instead.
    """
    root = Path(root)
    reference_path = Path(reference_snapshot)
    reference = load_reference_snapshot(reference_path)
    report = validate_submissions(root=root, snapshot_path=reference_path)
    invalid = report["counts"]["invalid"]
    if report["errors"] or invalid:
        raise ContractError(
            "refusing to render the leaderboard: "
            f"{invalid} invalid submission(s) and {len(report['errors'])} "
            "repository error(s); run `python -m spb leaderboard validate`")
    section = _render_section(report, reference)
    if readme is None:
        return section
    readme_path = Path(readme)
    try:
        text = readme_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read README at {readme_path}: {exc}") from exc
    return splice_readme_section(text, section)


def update_readme(root=DEFAULT_ROOT,
                  reference_snapshot=REFERENCE_SNAPSHOT,
                  readme=DEFAULT_README):
    """Write the rendered section into the README; return True if it changed."""
    readme_path = Path(readme)
    expected = render_leaderboard(root=root,
                                  reference_snapshot=reference_snapshot,
                                  readme=readme)
    try:
        current = readme_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read README at {readme_path}: {exc}") from exc
    if current == expected:
        return False
    atomic_write(readme_path, expected.encode("utf-8"))
    return True


def check_readme(root=DEFAULT_ROOT,
                 reference_snapshot=REFERENCE_SNAPSHOT,
                 readme=DEFAULT_README):
    """Return True when the committed README section is current."""
    readme_path = Path(readme)
    expected = render_leaderboard(root=root,
                                  reference_snapshot=reference_snapshot,
                                  readme=readme)
    try:
        current = readme_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read README at {readme_path}: {exc}") from exc
    return current == expected


# ---------------------------------------------------------------------------
# optional Harbor result extraction


def _trial_task_id(trial):
    """Best-effort task id from one Harbor trial result.

    Harbor job results carry ``task_name`` such as ``zeredy879/spb-<id>``; the
    last path segment is the Syz Pulse Bench task id.  A bare ``task_id`` is
    only used when it is a string (Harbor also uses an object there).
    """
    if not isinstance(trial, dict):
        return None
    for key in ("task_id", "taskId"):
        value = trial.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().rstrip("/").split("/")[-1]
    name = trial.get("task_name")
    if isinstance(name, str) and name.strip():
        return name.strip().rstrip("/").split("/")[-1]
    return None


def _trial_reward(trial):
    if not isinstance(trial, dict):
        return None
    value = trial.get("reward")
    if _is_number(value) or isinstance(value, bool):
        return value
    verifier_result = trial.get("verifier_result")
    if isinstance(verifier_result, dict):
        rewards = verifier_result.get("rewards")
        if isinstance(rewards, dict) and _is_number(rewards.get("reward")):
            return rewards["reward"]
        if _is_number(verifier_result.get("reward")):
            return verifier_result["reward"]
    for key in ("rewards", "metrics"):
        container = trial.get(key)
        if isinstance(container, dict) and _is_number(container.get("reward")):
            return container["reward"]
    return None


def _as_binary_reward(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if _is_integer(value) and value in (0, 1):
        return value
    return None


def _harbor_trials(result):
    if isinstance(result, list):
        return result
    if not isinstance(result, dict):
        return None
    for key in ("results", "trials"):
        value = result.get(key)
        if isinstance(value, list):
            return value
    if _trial_task_id(result) is not None and _trial_reward(result) is not None:
        return [result]
    return None


def _mapping_metrics(result):
    if not isinstance(result, dict) or not result:
        return None
    if any(key in result for key in
           ("schema_version", "results", "trials", "stats", "task_name",
            "verifier_result")):
        return None
    task_results = []
    for task_id, reward in result.items():
        if not isinstance(task_id, str) or not task_id:
            return None
        binary = _as_binary_reward(reward)
        if binary is None:
            return None
        task_results.append({"task_id": task_id, "reward": binary})
    return _summarise_metrics(task_results)


def _summarise_metrics(task_results):
    task_results = sorted(task_results, key=lambda item: item["task_id"])
    solved = sum(item["reward"] for item in task_results)
    total = len(task_results)
    return {
        "tasks_solved": solved,
        "tasks_total": total,
        "pass_at_1": round(solved / total, 6),
        "task_results": task_results,
    }


def extract_harbor_metrics(result):
    """Extract binary per-task metrics from a recognised Harbor result.

    Recognised inputs (offline, no Harbor import):

    * a mapping ``{task_id: reward}`` with binary rewards;
    * a list of Harbor trial results;
    * a dict with a ``results`` or ``trials`` list of trial results;
    * one Harbor per-trial ``result.json`` object (``task_name`` and
      ``verifier_result.rewards.reward``).

    Each trial must carry a ``task_name``/``task_id`` and a binary reward, and
    must not be an exception (Harbor errors are not benchmark zeros).  Returns
    ``{"tasks_solved", "tasks_total", "pass_at_1", "task_results"}`` or
    ``None`` when the format is unsupported or a trial cannot be scored.
    Aggregate Harbor job summaries (``stats.evals`` with only means and no
    per-trial task identities) are intentionally unsupported; extract from the
    per-trial result files instead.
    """
    mapping = _mapping_metrics(result)
    if mapping is not None:
        return mapping
    trials = _harbor_trials(result)
    if not trials:
        return None
    task_results = []
    seen = set()
    for trial in trials:
        if not isinstance(trial, dict):
            return None
        if trial.get("exception_info"):
            return None
        if trial.get("reward_valid") is False:
            return None
        task_id = _trial_task_id(trial)
        if not task_id:
            return None
        reward = _as_binary_reward(_trial_reward(trial))
        if reward is None:
            return None
        if task_id in seen:
            return None
        seen.add(task_id)
        task_results.append({"task_id": task_id, "reward": reward})
    return _summarise_metrics(task_results)


# ---------------------------------------------------------------------------
# CLI hooks


def _json(value):
    print(json.dumps(value, indent=1, sort_keys=True))


def _argument(arguments, name, default):
    value = getattr(arguments, name, None)
    return default if value is None else value


def command_validate(arguments):
    root = Path(_argument(arguments, "root", DEFAULT_ROOT))
    snapshot_path = Path(_argument(arguments, "snapshot", REFERENCE_SNAPSHOT))
    try:
        report = validate_submissions(root=root, snapshot_path=snapshot_path)
    except ContractError as exc:
        print(f"spb: {exc}", file=sys.stderr)
        return 3
    _json(report)
    if report["ok"]:
        return 0
    counts = report["counts"]
    print(
        f"spb: leaderboard validation failed: {counts['invalid']} invalid "
        f"submission(s), {len(report['errors'])} repository error(s)",
        file=sys.stderr)
    return 1


def command_render(arguments):
    root = Path(_argument(arguments, "root", DEFAULT_ROOT))
    reference_snapshot = Path(
        _argument(arguments, "reference_snapshot", REFERENCE_SNAPSHOT))
    readme = Path(_argument(arguments, "readme", DEFAULT_README))
    write = bool(getattr(arguments, "write", False))
    check = bool(getattr(arguments, "check", False))
    if write and check:
        print("spb: --write and --check are mutually exclusive", file=sys.stderr)
        return 2
    try:
        if check:
            up_to_date = check_readme(root=root,
                                      reference_snapshot=reference_snapshot,
                                      readme=readme)
            if not up_to_date:
                print(
                    "spb: the rendered leaderboard section is out of date; "
                    "run `python -m spb leaderboard render --write`",
                    file=sys.stderr)
                return 1
            _json({"readme": str(readme), "up_to_date": True, "changed": False})
            return 0
        if write:
            changed = update_readme(root=root,
                                    reference_snapshot=reference_snapshot,
                                    readme=readme)
            _json({"readme": str(readme), "up_to_date": True,
                   "changed": changed})
            return 0
        section = render_leaderboard(root=root,
                                     reference_snapshot=reference_snapshot,
                                     readme=None)
        sys.stdout.write(section)
        return 0
    except ContractError as exc:
        print(f"spb: {exc}", file=sys.stderr)
        return 3


def _add_validate_parser(subparsers):
    validate = subparsers.add_parser(
        "validate",
        help="validate every submission against the reference snapshot")
    validate.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT),
                          help="leaderboard directory (default: leaderboard)")
    validate.add_argument("--snapshot", type=Path,
                          default=Path(REFERENCE_SNAPSHOT),
                          help="designated reference snapshot pointer")
    validate.set_defaults(handler=command_validate)


def _add_render_parser(subparsers):
    render = subparsers.add_parser(
        "render", help="render the README leaderboard section")
    render.add_argument("--root", type=Path, default=Path(DEFAULT_ROOT),
                        help="leaderboard directory (default: leaderboard)")
    render.add_argument("--reference-snapshot", type=Path,
                        default=Path(REFERENCE_SNAPSHOT),
                        help="designated reference snapshot pointer")
    render.add_argument("--readme", type=Path, default=Path(DEFAULT_README),
                        help="README file containing the leaderboard markers")
    mode = render.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true",
                      help="update the README section in place")
    mode.add_argument("--check", action="store_true",
                      help="exit nonzero when the README section is stale")
    render.set_defaults(handler=command_render)


def register(subparsers):
    """Add ``spb leaderboard validate|render`` to existing argparse subparsers.

    The maintainer wires this once in ``spb/__main__.py``::

        from .leaderboard import register as register_leaderboard
        register_leaderboard(commands)
    """
    parser = subparsers.add_parser(
        "leaderboard",
        help="validate and render community leaderboard submissions")
    actions = parser.add_subparsers(dest="leaderboard_command", required=True)
    _add_validate_parser(actions)
    _add_render_parser(actions)
    return parser


def main(argv=None):
    """Standalone ``python -m spb.leaderboard`` entry point."""
    parser = argparse.ArgumentParser(
        prog="spb leaderboard",
        description="Validate and render the community leaderboard.")
    commands = parser.add_subparsers(dest="command", required=True)
    _add_validate_parser(commands)
    _add_render_parser(commands)
    arguments = parser.parse_args(argv)
    return arguments.handler(arguments)


__all__ = [
    "ARTIFACT_VALIDATED",
    "BEGIN_MARKER",
    "END_MARKER",
    "GENERATED",
    "INDEPENDENTLY_REPRODUCED",
    "REFERENCE_SNAPSHOT",
    "REPORTS",
    "SELF_REPORTED",
    "SUBMISSIONS",
    "TRUST_LEVELS",
    "check_readme",
    "command_render",
    "command_validate",
    "extract_harbor_metrics",
    "load_reference_snapshot",
    "load_snapshot_file",
    "main",
    "register",
    "render_leaderboard",
    "report_url",
    "splice_readme_section",
    "update_readme",
    "validate_submissions",
]


if __name__ == "__main__":
    sys.exit(main())
