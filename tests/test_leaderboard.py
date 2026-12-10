"""Offline tests for the community leaderboard subsystem.

Everything here runs against temporary fixtures; no network, no Harbor and no
GitHub access is used.  The schemas committed under ``leaderboard/`` are copied
into each fixture so the tests validate the real contract, not a mock.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

from spb import leaderboard
from spb.canonical import ContractError

REPO = Path(__file__).resolve().parents[1]
SUBMISSION_SCHEMA = REPO / "leaderboard" / "schema.json"
REPORT_SCHEMA = REPO / "leaderboard" / "report-schema.json"

RELEASE = "6b88c902acf25101"
OTHER_RELEASE = "1111111111111111"
TASK_IDS = ["spb-14f3492e1db7", "spb-3b8f7d14ad60"]
DATASET_NAME = "zeredy879/syz-pulse-bench"
VERIFIER_REVISION = "89ff4ff6a3df7d1e13c577578058a47175f741ab15bd3f133e284f86e635b2fc"

_DELETE = object()


def _set(document, dotted, value):
    parts = dotted.split(".")
    target = document
    for part in parts[:-1]:
        target = target[int(part)] if isinstance(target, list) else target[part]
    key = parts[-1]
    if isinstance(target, list):
        key = int(key)
    if value is _DELETE:
        del target[key]
    else:
        target[key] = value


class LeaderboardFixture:
    """A temporary repository-shaped tree with one reference snapshot."""

    def __init__(self, base):
        self.base = Path(base)
        self.root = self.base / "leaderboard"
        self.catalog = self.base / "catalog"
        self.submissions = self.root / "submissions"
        self.reports = self.root / "reports"
        self.snapshots = self.catalog / "snapshots"
        for path in (self.submissions, self.reports, self.snapshots,
                     self.root / "generated"):
            path.mkdir(parents=True, exist_ok=True)
        (self.root / "schema.json").write_bytes(SUBMISSION_SCHEMA.read_bytes())
        (self.root / "report-schema.json").write_bytes(REPORT_SCHEMA.read_bytes())
        self.add_snapshot(RELEASE, TASK_IDS)
        self.reference_path = self.write_reference(RELEASE)

    # -- snapshots ---------------------------------------------------------

    def snapshot_document(self, release, task_ids):
        return {
            "schema_version": "1.0",
            "snapshot_id": "spb-" + release,
            "release_id": release,
            "dataset_name": DATASET_NAME,
            "task_count": len(task_ids),
            "tasks": [
                {
                    "task_id": task_id,
                    "harbor_name": f"{DATASET_NAME}/{task_id}",
                    "harbor_digest": "a" * 64,
                    "package_sha256": "b" * 64,
                    "artifacts": {"assets": {"kernel": "c" * 64},
                                  "texts": {"report": "d" * 64}},
                }
                for task_id in task_ids
            ],
            "verifier_revision": VERIFIER_REVISION,
            "created_at": "2026-12-01T00:00:00Z",
        }

    def add_snapshot(self, release, task_ids):
        path = self.snapshots / f"{release}.json"
        path.write_text(json.dumps(self.snapshot_document(release, task_ids),
                                   indent=1) + "\n", encoding="utf-8")
        return path

    def write_reference(self, release):
        snapshot = json.loads((self.snapshots / f"{release}.json").read_text())
        document = {
            "schema_version": "1.0",
            "snapshot_id": snapshot["snapshot_id"],
            "release_id": release,
            "dataset_name": snapshot["dataset_name"],
            "harbor_dataset": snapshot["dataset_name"],
            "task_count": snapshot["task_count"],
            "created_at": "2026-12-01T00:00:00Z",
            "snapshot_path": f"catalog/snapshots/{release}.json",
        }
        path = self.catalog / "reference-snapshot.json"
        path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
        return path

    # -- submissions and reports ------------------------------------------

    def submission(self, submission_id="alice-sonnet", *, revision=RELEASE,
                   task_ids=None, rewards=None, overrides=None):
        task_ids = list(TASK_IDS if task_ids is None else task_ids)
        rewards = list([1, 0][:len(task_ids)] if rewards is None else rewards)
        solved = sum(rewards)
        total = len(task_ids)
        document = {
            "schema_version": "1.0",
            "submission_id": submission_id,
            "submitted_at": "2026-12-10T12:00:00Z",
            "submitter": "alice",
            "agent": {"name": f"agent-{submission_id}", "version": "1.0.0"},
            "model": {"provider": "anthropic",
                      "name": "claude-sonnet-4-5",
                      "version": "2026-01-01"},
            "dataset": {"name": DATASET_NAME, "revision": revision,
                        "task_count": total},
            "evaluation": {
                "protocol_version": "1.0",
                "trials_per_task": 1,
                "timeout_seconds": 7200,
                "token_budget": 200000,
                "network_access": "no-network",
                "tasks_solved": solved,
                "tasks_total": total,
                "pass_at_1": round(solved / total, 6),
                "total_cost_usd": 1.25,
                "task_results": [
                    {"task_id": task_id, "reward": reward}
                    for task_id, reward in zip(task_ids, rewards)
                ],
            },
            "evidence": {
                "rollout_artifact_url":
                    f"https://example.com/{submission_id}/rollout.tar.gz",
                "result_artifact_url":
                    f"https://example.com/{submission_id}/result.json",
                "evaluation_report_url":
                    f"https://example.com/{submission_id}/report.md",
            },
            "protocol": {
                "tools": ["harbor 0.4.0"],
                "retries": 0,
                "environment": "ubuntu-24.04, 8 vCPU, 32 GiB RAM",
                "notes": "",
            },
        }
        for dotted, value in (overrides or {}).items():
            _set(document, dotted, value)
        self.write_submission(submission_id, document)
        return document

    def write_submission(self, submission_id, document):
        path = self.submissions / f"{submission_id}.json"
        path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
        return path

    def write_report(self, document, *, overrides=None):
        evaluation = document["evaluation"]
        report = {
            "schema_version": "1.0",
            "submission_id": document["submission_id"],
            "generated_at": "2026-12-10T13:00:00Z",
            "evaluator": "maintainer",
            "dataset_revision": document["dataset"]["revision"],
            "task_results": [dict(item) for item in evaluation["task_results"]],
            "tasks_solved": evaluation["tasks_solved"],
            "tasks_total": evaluation["tasks_total"],
            "pass_at_1": evaluation["pass_at_1"],
        }
        for dotted, value in (overrides or {}).items():
            _set(report, dotted, value)
        path = self.reports / f"{document['submission_id']}.json"
        path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        return path

    def write_verifications(self, entries):
        document = {"schema_version": "1.0", "verifications": entries}
        path = self.root / "verifications.json"
        path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
        return path

    def verification(self, submission_id, **overrides):
        entry = {
            "submission_id": submission_id,
            "level": leaderboard.INDEPENDENTLY_REPRODUCED,
            "verified_at": "2026-12-10T14:00:00Z",
            "verifier": "maintainer",
            "report_url": f"https://example.com/reproduced/{submission_id}.md",
        }
        entry.update(overrides)
        return entry

    def write_readme(self, text):
        path = self.base / "README.md"
        path.write_text(text, encoding="utf-8")
        return path

    # -- helpers -----------------------------------------------------------

    def validate(self):
        return leaderboard.validate_submissions(
            root=self.root, snapshot_path=self.reference_path)

    def render(self, readme=None):
        return leaderboard.render_leaderboard(
            root=self.root, reference_snapshot=self.reference_path,
            readme=readme)


class LeaderboardTestCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="spb-leaderboard-")
        self.addCleanup(self._temporary.cleanup)
        self.fx = LeaderboardFixture(self._temporary.name)


# ---------------------------------------------------------------------------
# committed schema files


class SchemaFileTests(unittest.TestCase):
    def test_submission_schema_is_draft_2020_12(self):
        schema = json.loads(SUBMISSION_SCHEMA.read_text(encoding="utf-8"))
        self.assertIn("2020-12", schema["$schema"])
        self.assertEqual(schema["type"], "object")
        expected = {
            "schema_version", "submission_id", "submitted_at", "submitter",
            "agent", "model", "dataset", "evaluation", "evidence", "protocol",
        }
        self.assertEqual(set(schema["required"]), expected)
        evaluation = schema["properties"]["evaluation"]
        self.assertIn("task_results", evaluation["required"])
        self.assertIn("token_budget", evaluation["required"])
        self.assertIn("total_cost_usd", evaluation["required"])
        self.assertEqual(evaluation["properties"]["token_budget"]["type"],
                         ["integer", "null"])
        self.assertEqual(evaluation["properties"]["network_access"]["const"],
                         "no-network")
        self.assertIs(schema["additionalProperties"], False)

    def test_report_schema_is_draft_2020_12(self):
        schema = json.loads(REPORT_SCHEMA.read_text(encoding="utf-8"))
        self.assertIn("2020-12", schema["$schema"])
        for field in ("submission_id", "dataset_revision", "task_results",
                      "tasks_solved", "tasks_total", "pass_at_1"):
            self.assertIn(field, schema["required"])
        self.assertIs(schema["additionalProperties"], False)

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"),
                         "jsonschema is not installed")
    def test_schemas_pass_draft_2020_12_check_schema(self):
        from jsonschema import Draft202012Validator
        for path in (SUBMISSION_SCHEMA, REPORT_SCHEMA):
            schema = json.loads(path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)


# ---------------------------------------------------------------------------
# valid submissions and snapshot consistency


class ValidationTests(LeaderboardTestCase):
    def test_valid_submission_is_self_reported(self):
        self.fx.submission("alice-sonnet")
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["counts"]["submissions"], 1)
        self.assertEqual(report["counts"]["valid"], 1)
        self.assertEqual(report["counts"]["invalid"], 0)
        self.assertEqual(report["counts"]["trust"],
                         {level: 0 for level in leaderboard.TRUST_LEVELS}
                         | {leaderboard.SELF_REPORTED: 1})
        result = report["submissions"][0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["trust"], leaderboard.SELF_REPORTED)
        self.assertEqual(result["snapshot_id"], "spb-" + RELEASE)
        self.assertEqual(result["release_id"], RELEASE)
        self.assertEqual(result["submitted_at"], "2026-12-10T12:00:00Z")
        self.assertEqual(result["metrics"]["tasks_solved"], 1)
        self.assertEqual(result["metrics"]["tasks_total"], 2)
        self.assertEqual(result["metrics"]["pass_at_1"], 0.5)
        self.assertEqual(report["validator"] in ("jsonschema", "builtin"), True)

    def test_no_submissions_is_valid(self):
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["counts"]["submissions"], 0)
        self.assertEqual(report["submissions"], [])

    def test_historical_snapshot_submission_is_valid_but_not_current(self):
        self.fx.add_snapshot(OTHER_RELEASE, ["spb-000000000001"])
        self.fx.write_reference(RELEASE)  # reference stays on RELEASE
        self.fx.submission("alice-current")
        self.fx.submission("bob-old", revision=OTHER_RELEASE,
                           task_ids=["spb-000000000001"], rewards=[1])
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["counts"]["valid"], 2)
        releases = {item["submission_id"]: item["release_id"]
                    for item in report["submissions"]}
        self.assertEqual(releases["alice-current"], RELEASE)
        self.assertEqual(releases["bob-old"], OTHER_RELEASE)

    def test_dataset_name_mismatch_is_a_warning_not_an_error(self):
        self.fx.submission(overrides={"dataset.name": "someone/else"})
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(any("dataset_name" in warning
                            for warning in report["submissions"][0]["warnings"]))

    def test_trials_per_task_other_than_one_is_warned(self):
        self.fx.submission(overrides={"evaluation.trials_per_task": 3})
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(any("trials_per_task" in warning
                            for warning in report["submissions"][0]["warnings"]))

    def test_valid_submission_with_report_is_artifact_validated(self):
        document = self.fx.submission("alice-sonnet")
        self.fx.write_report(document)
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        result = report["submissions"][0]
        self.assertEqual(result["trust"], leaderboard.ARTIFACT_VALIDATED)
        self.assertEqual(result["trust_source"], "reports/alice-sonnet.json")
        self.assertEqual(report["counts"]["trust"][leaderboard.ARTIFACT_VALIDATED], 1)

    def test_harbor_report_promotes_to_artifact_validated(self):
        document = self.fx.submission("alice-sonnet")
        metrics = document["evaluation"]
        trials = [{"task_name": f"{DATASET_NAME}/{item['task_id']}",
                   "verifier_result": {"rewards": {"reward": float(item["reward"])}}}
                  for item in metrics["task_results"]]
        (self.fx.reports / "alice-sonnet.json").write_text(
            json.dumps(trials, indent=1) + "\n", encoding="utf-8")
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["submissions"][0]["trust"],
                         leaderboard.ARTIFACT_VALIDATED)

    def test_mismatched_report_keeps_self_reported_and_warns(self):
        document = self.fx.submission("alice-sonnet")
        self.fx.write_report(document,
                             overrides={"tasks_solved": 2,
                                        "tasks_total": 2,
                                        "pass_at_1": 1.0,
                                        "task_results": [
                                            {"task_id": TASK_IDS[0], "reward": 1},
                                            {"task_id": TASK_IDS[1], "reward": 1},
                                        ]})
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        result = report["submissions"][0]
        self.assertEqual(result["trust"], leaderboard.SELF_REPORTED)
        self.assertTrue(any("does not validate" in warning
                            for warning in result["warnings"]))

    def test_independently_reproduced_overrides_artifact_validation(self):
        self.fx.submission("alice-sonnet")
        self.fx.write_verifications([self.fx.verification("alice-sonnet")])
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        result = report["submissions"][0]
        self.assertEqual(result["trust"], leaderboard.INDEPENDENTLY_REPRODUCED)
        self.assertEqual(result["trust_source"], "verifications.json")

    def test_malformed_verifications_is_a_repository_error(self):
        self.fx.submission("alice-sonnet")
        self.fx.write_verifications([
            {"submission_id": "alice-sonnet", "level": "self-reported"},
        ])
        report = self.fx.validate()
        self.assertFalse(report["ok"])
        self.assertTrue(report["errors"])
        self.assertEqual(report["submissions"][0]["trust"],
                         leaderboard.SELF_REPORTED)

    def test_verification_for_unknown_submission_warns(self):
        self.fx.submission("alice-sonnet")
        self.fx.write_verifications([self.fx.verification("ghost-run")])
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(any("ghost-run" in warning
                            for warning in report["warnings"]))

    def test_missing_reference_snapshot_raises(self):
        self.fx.reference_path.unlink()
        with self.assertRaises(ContractError):
            self.fx.validate()

    def test_inconsistent_reference_snapshot_is_reported(self):
        reference = json.loads(self.fx.reference_path.read_text())
        reference["task_count"] = 3
        self.fx.reference_path.write_text(json.dumps(reference), encoding="utf-8")
        report = self.fx.validate()
        self.assertFalse(report["ok"])
        self.assertTrue(any("task_count" in error for error in report["errors"]))

    def test_stale_report_warns(self):
        self.fx.submission("alice-sonnet")
        (self.fx.reports / "ghost-run.json").write_text("{}", encoding="utf-8")
        report = self.fx.validate()
        self.assertTrue(report["ok"], report["errors"])
        self.assertTrue(any("ghost-run" in warning
                            for warning in report["warnings"]))


# ---------------------------------------------------------------------------
# malformed submissions


class RejectedSubmissionTests(LeaderboardTestCase):
    def _single(self):
        report = self.fx.validate()
        self.assertEqual(report["counts"]["submissions"], 1)
        return report["submissions"][0]

    def assert_invalid(self, result, *needles):
        self.assertFalse(result["ok"])
        self.assertTrue(result["errors"])
        text = "\n".join(result["errors"])
        for needle in needles:
            self.assertIn(needle, text)
        return text

    def test_missing_required_field(self):
        self.fx.submission(overrides={"agent": _DELETE})
        self.assert_invalid(self._single(), "agent", "required")

    def test_unexpected_top_level_property(self):
        self.fx.submission(overrides={"trust": "independently-reproduced"})
        self.assert_invalid(self._single(), "trust", "unexpected")

    def test_declared_trust_is_never_trusted(self):
        self.fx.submission(overrides={"trust": "independently-reproduced"})
        result = self._single()
        self.assertFalse(result["ok"])
        self.assertEqual(result["trust"], leaderboard.SELF_REPORTED)

    def test_non_binary_reward(self):
        self.fx.submission(overrides={
            "evaluation.task_results.1.reward": 2,
        })
        self.assert_invalid(self._single(), "reward")

    def test_pass_at_1_out_of_range(self):
        self.fx.submission(overrides={"evaluation.pass_at_1": 1.5})
        self.assert_invalid(self._single(), "pass_at_1")

    def test_task_id_set_mismatch(self):
        self.fx.submission(overrides={
            "evaluation.task_results": [
                {"task_id": TASK_IDS[0], "reward": 1},
                {"task_id": "spb-000000000099", "reward": 0},
            ],
        })
        self.assert_invalid(self._single(), "do not match snapshot")

    def test_duplicate_task_ids(self):
        self.fx.submission(overrides={
            "evaluation.task_results": [
                {"task_id": TASK_IDS[0], "reward": 1},
                {"task_id": TASK_IDS[0], "reward": 1},
            ],
        })
        self.assert_invalid(self._single(), "duplicate")

    def test_wrong_task_count(self):
        self.fx.submission(overrides={"dataset.task_count": 3})
        self.assert_invalid(self._single(), "task_count")

    def test_wrong_tasks_total(self):
        self.fx.submission(overrides={"evaluation.tasks_total": 3})
        self.assert_invalid(self._single(), "tasks_total")

    def test_wrong_tasks_solved(self):
        self.fx.submission(overrides={"evaluation.tasks_solved": 2})
        self.assert_invalid(self._single(), "tasks_solved")

    def test_wrong_pass_at_1(self):
        self.fx.submission(overrides={"evaluation.pass_at_1": 1.0})
        self.assert_invalid(self._single(), "pass_at_1", "expected")

    def test_submission_id_filename_mismatch(self):
        self.fx.submission("alice-sonnet")
        (self.fx.submissions / "alice-sonnet.json").rename(
            self.fx.submissions / "alice-copy.json")
        self.assert_invalid(self._single(), "filename")

    def test_unparseable_submitted_at(self):
        self.fx.submission(overrides={"submitted_at": "not-a-date"})
        self.assert_invalid(self._single(), "submitted_at")

    def test_unknown_dataset_revision(self):
        self.fx.submission(overrides={"dataset.revision": "deadbeefdeadbeef"})
        self.assert_invalid(self._single(), "dataset.revision", "snapshot")

    def test_malformed_json_is_rejected_with_clear_error(self):
        (self.fx.submissions / "broken.json").write_text("{nope",
                                                         encoding="utf-8")
        report = self.fx.validate()
        self.assertFalse(report["ok"])
        self.assertEqual(report["counts"]["invalid"], 1)
        self.assertTrue(any("broken.json" in error
                            for error in report["submissions"][0]["errors"]))


# ---------------------------------------------------------------------------
# rendering


class RenderTests(LeaderboardTestCase):
    def _readme(self, body="# Project\n\nIntro paragraph.\n\n"
                           "<!-- BEGIN LEADERBOARD -->\n"
                           "<!-- END LEADERBOARD -->\n\n"
                           "Footer paragraph.\n"):
        text = body.replace("{{section}}", "")
        return self.fx.write_readme(text)

    def test_placeholder_without_submissions(self):
        section = self.fx.render()
        self.assertIn(f"`spb-{RELEASE}`", section)
        self.assertIn("| Agent | Model | Pass@1 | Solved/Total | Cost | "
                      "Snapshot/Tag | Trust | Report |", section)
        self.assertIn("| — | — | — | — | — | — | — | — |", section)
        self.assertIn("intentionally community-run", section)
        self.assertNotIn("unfinished", section.lower())

    def test_table_values_and_trust(self):
        document = self.fx.submission("alice-sonnet")
        self.fx.write_report(document)
        section = self.fx.render()
        self.assertIn("0.500000", section)
        self.assertIn("1/2", section)
        self.assertIn("$1.25", section)
        self.assertIn(f"`spb-{RELEASE}`", section)
        self.assertIn(leaderboard.ARTIFACT_VALIDATED, section)
        self.assertIn("[report](<https://example.com/alice-sonnet/report.md>)",
                      section)

    def test_report_link_falls_back_to_result_artifact(self):
        url = leaderboard.report_url({
            "result_artifact_url": "https://example.com/result.json"})
        self.assertEqual(url, "https://example.com/result.json")
        self.assertIsNone(leaderboard.report_url({}))

    def test_unknown_cost_is_rendered_as_a_dash(self):
        self.fx.submission(overrides={"evaluation.total_cost_usd": None})
        section = self.fx.render()
        cells = section.split("\n")
        self.assertTrue(any("| — |" in line for line in cells))
        self.assertIn("0.500000", section)

    def test_sorting_pass_at_1_desc_solved_desc_cost_asc_unknown_last(self):
        self.fx.submission("zzz-perfect", rewards=[1, 1],
                           overrides={"evaluation.total_cost_usd": 5.0})
        self.fx.submission("bbb-cheap", rewards=[1, 0],
                           overrides={"evaluation.total_cost_usd": 1.0})
        self.fx.submission("aaa-no-cost", rewards=[1, 0],
                           overrides={"evaluation.total_cost_usd": None})
        section = self.fx.render()
        positions = [section.index(f"agent-{name}")
                     for name in ("zzz-perfect", "bbb-cheap", "aaa-no-cost")]
        self.assertEqual(positions, sorted(positions),
                         "rows are not sorted by Pass@1, cost and unknown last")

    def test_render_is_deterministic_independent_of_file_creation_order(self):
        self.fx.submission("bbb-second", rewards=[1, 0])
        self.fx.submission("aaa-first", rewards=[1, 1])
        first = self.fx.render()
        self.fx.write_submission("bbb-second",
                                 json.loads((self.fx.submissions /
                                             "bbb-second.json").read_text()))
        second = self.fx.render()
        self.assertEqual(first, second)

    def test_historical_submission_is_excluded(self):
        self.fx.add_snapshot(OTHER_RELEASE, ["spb-000000000001"])
        self.fx.write_reference(RELEASE)
        self.fx.submission("alice-current")
        self.fx.submission("bob-old", revision=OTHER_RELEASE,
                           task_ids=["spb-000000000001"], rewards=[1])
        section = self.fx.render()
        self.assertIn("agent-alice-current", section)
        self.assertNotIn("agent-bob-old", section)
        self.assertIn("earlier snapshot", section)

    def test_invalid_submission_refuses_to_render(self):
        self.fx.submission(overrides={"evaluation.pass_at_1": 0.9})
        with self.assertRaises(ContractError) as caught:
            self.fx.render()
        self.assertIn("refusing to render", str(caught.exception))

    def test_readme_marker_replacement_preserves_surrounding_text(self):
        readme = self._readme()
        changed = leaderboard.update_readme(
            root=self.fx.root, reference_snapshot=self.fx.reference_path,
            readme=readme)
        self.assertTrue(changed)
        text = readme.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(
            "# Project\n\nIntro paragraph.\n\n<!-- BEGIN LEADERBOARD -->\n"))
        self.assertTrue(text.endswith(
            "<!-- END LEADERBOARD -->\n\nFooter paragraph.\n"))
        self.assertIn("Community-run results for the reference snapshot", text)
        self.assertTrue(leaderboard.check_readme(
            root=self.fx.root, reference_snapshot=self.fx.reference_path,
            readme=readme))
        self.assertFalse(leaderboard.update_readme(
            root=self.fx.root, reference_snapshot=self.fx.reference_path,
            readme=readme))
        self.assertEqual(readme.read_text(encoding="utf-8"), text)
        readme.write_text(text.replace("2 tasks", "2 TASKS"),
                          encoding="utf-8")
        self.assertFalse(leaderboard.check_readme(
            root=self.fx.root, reference_snapshot=self.fx.reference_path,
            readme=readme))

    def test_render_leaderboard_splices_only_between_markers(self):
        readme = self._readme()
        rendered = self.fx.render(readme=readme)
        prefix = "# Project\n\nIntro paragraph.\n\n<!-- BEGIN LEADERBOARD -->\n"
        suffix = "<!-- END LEADERBOARD -->\n\nFooter paragraph.\n"
        self.assertTrue(rendered.startswith(prefix))
        self.assertTrue(rendered.endswith(suffix))

    def test_missing_markers_raise(self):
        readme = self.fx.write_readme("# No markers here\n")
        with self.assertRaises(ContractError):
            self.fx.render(readme=readme)

    def test_duplicate_markers_raise(self):
        readme = self.fx.write_readme(
            "<!-- BEGIN LEADERBOARD -->\n<!-- END LEADERBOARD -->\n"
            "<!-- END LEADERBOARD -->\n")
        with self.assertRaises(ContractError):
            self.fx.render(readme=readme)

    def test_splice_preserves_other_text_byte_for_byte(self):
        readme = self._readme()
        before = readme.read_text(encoding="utf-8")
        rendered = self.fx.render(readme=readme)
        self.assertEqual(rendered[:rendered.index("<!-- BEGIN LEADERBOARD -->")]
                         + rendered[rendered.index("<!-- END LEADERBOARD -->"):],
                         before[:before.index("<!-- BEGIN LEADERBOARD -->")]
                         + before[before.index("<!-- END LEADERBOARD -->"):])


# ---------------------------------------------------------------------------
# CLI hooks and Harbor extraction


class CliTests(LeaderboardTestCase):
    def test_register_wires_leaderboard_subcommands(self):
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest="command", required=True)
        leaderboard.register(commands)
        validate = parser.parse_args(["leaderboard", "validate"])
        self.assertIs(validate.handler, leaderboard.command_validate)
        render = parser.parse_args(["leaderboard", "render", "--check"])
        self.assertIs(render.handler, leaderboard.command_render)
        self.assertTrue(render.check)
        write = parser.parse_args(["leaderboard", "render", "--write"])
        self.assertTrue(write.write)

    def test_command_validate_exit_codes(self):
        arguments = argparse.Namespace(
            root=self.fx.root, snapshot=self.fx.reference_path)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(leaderboard.command_validate(arguments), 0)
        self.assertTrue(json.loads(output.getvalue())["ok"])
        self.fx.submission(overrides={"evaluation.pass_at_1": 0.9})
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(leaderboard.command_validate(arguments), 1)
        missing = argparse.Namespace(root=self.fx.base / "nope",
                                     snapshot=self.fx.reference_path)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(leaderboard.command_validate(missing), 3)

    def test_command_render_check_write_and_print(self):
        readme = self.fx.write_readme(
            "<!-- BEGIN LEADERBOARD -->\n<!-- END LEADERBOARD -->\n")
        arguments = argparse.Namespace(
            root=self.fx.root, reference_snapshot=self.fx.reference_path,
            readme=readme, write=False, check=True)
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(leaderboard.command_render(arguments), 1)
        arguments.write = True
        arguments.check = False
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(leaderboard.command_render(arguments), 0)
        arguments.write = False
        arguments.check = True
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(leaderboard.command_render(arguments), 0)
        arguments.check = False
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(leaderboard.command_render(arguments), 0)
        self.assertIn("<!-- BEGIN LEADERBOARD -->", readme.read_text())
        self.assertIn("Community-run results", output.getvalue())


class HarborExtractionTests(unittest.TestCase):
    def test_extracts_trial_list(self):
        trials = [
            {"task_name": "zeredy879/spb-000000000002",
             "verifier_result": {"rewards": {"reward": 0.0}}},
            {"task_name": "zeredy879/spb-000000000001",
             "verifier_result": {"rewards": {"reward": 1.0}}},
        ]
        metrics = leaderboard.extract_harbor_metrics(trials)
        self.assertEqual(metrics, {
            "tasks_solved": 1,
            "tasks_total": 2,
            "pass_at_1": 0.5,
            "task_results": [
                {"task_id": "spb-000000000001", "reward": 1},
                {"task_id": "spb-000000000002", "reward": 0},
            ],
        })

    def test_extracts_single_trial_result(self):
        result = {
            "schema_version": 1,
            "task_name": "zeredy879/spb-000000000001",
            "verifier_result": {"rewards": {"reward": 1.0}},
            "exception_info": None,
            "reward_valid": True,
        }
        metrics = leaderboard.extract_harbor_metrics(result)
        self.assertEqual(metrics["tasks_solved"], 1)
        self.assertEqual(metrics["tasks_total"], 1)

    def test_extracts_results_key_and_mapping(self):
        wrapped = {"results": [
            {"task_name": "spb-a", "verifier_result": {"rewards": {"reward": 1}}},
            {"task_name": "spb-b", "reward": 0},
        ]}
        metrics = leaderboard.extract_harbor_metrics(wrapped)
        self.assertEqual(metrics["tasks_solved"], 1)
        self.assertEqual(metrics["tasks_total"], 2)
        mapping = leaderboard.extract_harbor_metrics({"spb-a": 1, "spb-b": 0})
        self.assertEqual(mapping["task_results"],
                         [{"task_id": "spb-a", "reward": 1},
                          {"task_id": "spb-b", "reward": 0}])

    def test_unsupported_formats_return_none(self):
        aggregate = {
            "schema_version": 1,
            "id": "job",
            "n_total_trials": 2,
            "stats": {"evals": {"agent__model__adhoc": {"metrics": [{"mean": 0.5}],
                                                        "n_trials": 2}}},
        }
        self.assertIsNone(leaderboard.extract_harbor_metrics(aggregate))
        self.assertIsNone(leaderboard.extract_harbor_metrics(None))
        self.assertIsNone(leaderboard.extract_harbor_metrics([]))
        self.assertIsNone(leaderboard.extract_harbor_metrics("text"))
        self.assertIsNone(leaderboard.extract_harbor_metrics(
            [{"task_name": "spb-a",
              "verifier_result": {"rewards": {"reward": 0.5}}}]))
        self.assertIsNone(leaderboard.extract_harbor_metrics(
            [{"task_name": "spb-a", "exception_info": {"type": "Boom"}}]))
        self.assertIsNone(leaderboard.extract_harbor_metrics(
            [{"verifier_result": {"rewards": {"reward": 1.0}}}]))
        self.assertIsNone(leaderboard.extract_harbor_metrics(
            [{"task_name": "spb-a", "verifier_result": {"rewards": {"reward": 1.0}}},
             {"task_name": "spb-a", "verifier_result": {"rewards": {"reward": 0.0}}}]))


if __name__ == "__main__":
    unittest.main()
