# Leaderboard operations

The community leaderboard is a reviewed list of **community-run** evaluations
of one immutable Syz Pulse Bench dataset snapshot. The project owner cannot fund
inference or host a centralized evaluation service, so results arrive as pull
requests containing a machine-readable submission plus public evidence. This
document is for maintainers and researchers who need to understand how a row is
validated, what the trust levels mean, and how the reference snapshot is rolled
forward.

The user-facing submission guide is
[`leaderboard/README.md`](../leaderboard/README.md); the evaluation rules are
[`leaderboard/protocol.md`](../leaderboard/protocol.md).

## Design constraints

- **No paid inference.** Maintainers never run model rollouts for the
  leaderboard and never accept or spend API credits on a submission. The
  submitter funds and performs the evaluation.
- **No hosted evaluation.** There is no leaderboard server. The list is a
  Markdown table rendered from committed JSON into the README.
- **Evidence first.** A valid submission without inspectable evidence is
  `self-reported`; it is still displayed, with that label.
- **Never fabricate a score.** The renderer copies validated numbers from
  committed submissions. It does not fill gaps, estimate missing rows or
  resurrect scores from unvalidated files.
- **Offline, read-only validation.** `spb leaderboard validate` reads committed
  JSON and Markdown. It never fetches a URL, never executes submitted content
  and never imports Harbor.

## Snapshot contract

The leaderboard is pinned to immutable snapshots, not to the rolling release.

`catalog/reference-snapshot.json` designates the snapshot shown on the README:

```json
{
  "schema_version": "1.0",
  "snapshot_id": "spb-<release_id>",
  "release_id": "<16 hex>",
  "dataset_name": "zeredy879/syz-pulse-bench",
  "harbor_dataset": "zeredy879/syz-pulse-bench",
  "task_count": 5,
  "created_at": "<ISO 8601>",
  "snapshot_path": "catalog/snapshots/<release_id>.json",
  "reason": "<why this snapshot became the reference>"
}
```

`catalog/snapshots/<release_id>.json` is the immutable document that a
submission cites:

```json
{
  "schema_version": "1.0",
  "snapshot_id": "spb-<release_id>",
  "release_id": "<16 hex>",
  "dataset_name": "zeredy879/syz-pulse-bench",
  "task_count": 5,
  "tasks": [
    {
      "task_id": "spb-<id>",
      "harbor_name": "zeredy879/spb-<id>",
      "harbor_digest": "sha256:<...>",
      "package_sha256": "<64 hex>",
      "artifacts": {"assets": {"...": "<sha256>"}, "texts": {"...": "<sha256>"}}
    }
  ],
  "verifier_revision": "<64 hex>",
  "dataset_content_hash": "<64 hex>",
  "harbor": {"dataset": "...", "revision": "...", "tags": ["..."]},
  "created_at": "<ISO 8601>"
}
```

Rules enforced by the validator:

- a submission's `dataset.revision` is a release id (`<16 lowercase hex>`) or
  the snapshot id (`spb-<release_id>`) and must resolve to a committed snapshot
  under `catalog/snapshots/`;
- the revision is **not** required to be the designated reference snapshot:
  historical submissions stay valid and committed, but only rows for the
  reference snapshot appear on the README table;
- snapshot `task_count` must equal `len(tasks)`; task ids are unique and match
  `spb-*`;
- the reference snapshot pointer must agree with the snapshot document
  (`snapshot_id`, `dataset_name`, `task_count`) and its `snapshot_path` must
  name the resolved snapshot file.

Snapshots are write-once. If a snapshot file is ever wrong, publish a corrected
release id through the normal release path and move the reference; do not
rewrite the old snapshot.

## Reference snapshot policy

- The designated reference snapshot is changed only by a **manual maintainer
  action**, normally after a new release has been published and snapshotted.

  ```bash
  python -m spb snapshot show
  python -m spb snapshot set-reference <release_id> --reason "<why>"
  ```

- No CI job and no leaderboard renderer ever moves the reference. The push-main
  leaderboard workflow only re-renders the README.
- Rolling a reference forward has these effects:
  - the README table immediately shows submissions whose resolved release id is
    the new reference and hides earlier-snapshot rows (they remain committed and
    valid);
  - existing `reports/` and `verifications.json` entries are untouched; a
    verification entry survives independently of the displayed snapshot;
  - the set of acceptable `task_results` changes for new submissions. A
    submission can never be edited in place to switch snapshot: publish a new
    `submission_id`.
- Rolling the reference backward is technically possible but discouraged; it
  re-displays older submissions and should be recorded in the reference
  document's `reason`.

## Submission lifecycle

```text
author runs a snapshot under protocol v1
  → publishes rollout/result/report evidence
  → PR: adds leaderboard/submissions/<submission_id>.json
  → CI (read-only, no secrets): python -m spb leaderboard validate
  → maintainer review: evidence opened, protocol checked
      → optional artifact validation: commit reports/<submission_id>.json
      → optional independent reproduction: add verifications.json entry
  → merge to main
  → push workflow: validate + render --write + commit README section
```

CI validates structure; it cannot validate truth. Human review is the only
protection against fabricated or out-of-protocol evidence, and it is imperfect
by design; see the non-enforceability caveat in the protocol.

## Validation rules

`python -m spb leaderboard validate` returns a JSON report and exit code `0`
(valid), `1` (invalid submissions or repository errors) or `3` (unusable
inputs). It performs:

| Check | Detail |
| --- | --- |
| Schema | Submission against `leaderboard/schema.json` draft 2020-12, including unknown-field rejection. |
| Identity | `submission_id` is a lowercase slug and equals the filename stem; ids are unique. |
| Timestamp | `submitted_at` parses as ISO 8601 with a timezone offset. |
| Snapshot | `dataset.revision` resolves to a committed, structurally valid snapshot. |
| Task membership | `task_results` task ids are exactly the snapshot task set, without duplicates. |
| Counts | `dataset.task_count == evaluation.tasks_total == snapshot.task_count == len(task_results)`. |
| Arithmetic | `tasks_solved == sum(reward)`; `tasks_solved <= tasks_total`; `pass_at_1 == round(tasks_solved / tasks_total, 6)`. |
| Rewards | Binary integers only. |
| Evidence | Three public `https://` URLs present per schema. |
| Report | A matching `reports/<submission_id>.json` promotes to `artifact-validated`; a mismatched or invalid report is a warning and the row stays `self-reported`. |
| Verification | A valid `verifications.json` entry promotes to `independently-reproduced`; malformed or duplicate entries are repository errors; entries for unknown submissions are warnings. |
| Repository | Reference snapshot consistency, stale reports and stale verification entries are reported. |

Warnings do not fail validation; errors do. The CLI prints the full report so a
reviewer can paste it into a pull-request comment.

A missing schema, missing or malformed reference snapshot or missing leaderboard
root raises a contract error (exit `3`), because those are repository
configuration problems that a submission PR cannot fix.

## Trust levels

Trust is assigned from maintainer-controlled files only. A submission that
declares a trust field is invalid (the schema rejects unknown properties), so a
submitter cannot self-promote.

| Level | Assigned from | What it claims | What it does not claim |
| --- | --- | --- | --- |
| `self-reported` | Automatic minimum for a valid submission. | The record is internally consistent with a committed snapshot. | Nothing was inspected; the score may be dishonest or wrong. |
| `artifact-validated` | `leaderboard/reports/<submission_id>.json` that validates and matches the submission's revision, task results and metrics. | A maintainer opened the public evidence and reconciled it with the claimed per-task results. | No paid rollouts were re-run; the agent rollout itself was not necessarily re-executed. |
| `independently-reproduced` | A valid `leaderboard/verifications.json` entry with `level: "independently-reproduced"`, a different `verifier`, and a public `report_url`. | Another party independently ran or audited the evaluation under protocol v1 and published the result. | Model inference is stochastic; it does not mean bit-identical outputs. |

Reports and verifications are committed by maintainers in the same pull request
or a follow-up one. They are not editable by submitters.

### Producing an artifact-validation report

A report must be stored at `leaderboard/reports/<submission_id>.json` and
validate against `leaderboard/report-schema.json`. To validate artifacts:

1. open the three evidence URLs (no automation: CI never fetches them);
2. check the result artifact contains per-task rewards for exactly the
   snapshot's task set, and note any verifier errors or retries;
3. confirm the same revision, counts and pass@1 as the submission;
4. write the report with `submission_id`, `dataset_revision`, `task_results`,
   `tasks_solved`, `tasks_total`, `pass_at_1`, and optionally `artifact_urls`,
   `verifier_revision` and `notes`;
5. run `python -m spb leaderboard validate`; a mismatch shows up as a warning.

A Harbor-native per-trial `result.json` (or a `results`/`trials` list) can be
committed as the report when its task identities and binary rewards match; see
`spb/leaderboard.py::extract_harbor_metrics` for the accepted shapes. Aggregate
job summaries (means only) are rejected because they cannot prove per-task
membership.

### Adding an independent verification

Add an entry to `leaderboard/verifications.json`, then run the validator. All
of `submission_id`, `level`, `verified_at`, `verifier` and `report_url` are
required; `notes` is optional. The `verifier` must be a different person or
organisation than the submitter. A verification entry for a submission that no
longer exists is a warning, not an error, so historical entries can be kept
until cleaned up.

## Rendering

`python -m spb leaderboard render --write` replaces only the text between

```text
<!-- BEGIN LEADERBOARD -->
<!-- END LEADERBOARD -->
```

in the README and leaves all other text byte-for-byte untouched.
`--check` exits nonzero when the section is stale. The section is
deterministic and contains:

- one introductory sentence naming the reference snapshot and task count;
- the table `Agent | Model | Pass@1 | Solved/Total | Cost | Snapshot/Tag | Trust | Report`;
- rows sorted by `pass_at_1` descending, `tasks_solved` descending, cost
  ascending with unknown cost last, then `submitted_at`, then `submission_id`;
- `—` for unknown cost, and a `—` placeholder row when the current snapshot has
  no submissions (the empty table is intentional, not an unfinished pipeline);
- a note when valid submissions target earlier snapshots and are not shown.

The renderer refuses to render when any submission fails validation, so a
broken record can never be presented as a score. If the README markers are
missing, duplicated or out of order, rendering fails with a contract error
instead of guessing where the table belongs.

## CI/CD

`.github/workflows/leaderboard.yml` has two jobs:

| Trigger | Job | Permissions | Behaviour |
| --- | --- | --- | --- |
| `pull_request` touching the leaderboard paths, or `workflow_dispatch` | `validate` | `contents: read`, no secrets | Installs the project, runs `python -m spb leaderboard validate`. Nothing is written or fetched. |
| `push` to the default branch of the canonical repository, or `workflow_dispatch` on the default branch | `render` | `contents: write` only for this job | Validates, runs `render --write`, and commits only `README.md` if the section changed. Fork pushes never reach this job. |

Operational details:

- concurrency group `spb-leaderboard` with `cancel-in-progress: false` prevents
  simultaneous renders;
- all actions are pinned to commit SHAs;
- checkout uses `persist-credentials: false`; the job token is installed only
  around the push with `gh auth setup-git`, and pushes are retried by rebasing
  (never force-pushed);
- the render job commits as `github-actions[bot]` with a no-op exit when the
  section is already current, so a merged submission does not create empty
  commits;
- pull requests from forks run the read-only validation job only and cannot
  push.

## Security constraints

- Treat every committed submission, evidence URL and report as untrusted data.
  The validator parses JSON with duplicate-key and non-finite-number rejection
  and enforces a size limit, but reviewers are the control for content.
- Never fetch, render or execute evidence URLs in CI or on a maintainer host
  with credentials. Opening a link is a manual review action.
- Do not commit runnable content under `leaderboard/`: only JSON/Markdown
  documents and empty placeholder files. Executables, archives, scripts and
  credentials belong elsewhere (or not at all).
- Do not paste secrets, tokens, private logs or third-party personal data into
  a submission, report or verification entry. A submission found with leaked
  material must be removed, not merely edited.
- Reports and `verifications.json` are maintainer files. Protect the default
  branch (required review, status checks) so a submitter cannot gain trust by
  adding their own report.
- Path-filtered workflow triggers keep unrelated PRs from running the
  leaderboard jobs.
- The threat model explicitly includes fabricated evidence, cherry-picked
  results, oracle/reference-solution lookup, task hardcoding and undisclosed
  human intervention. Structural validation detects none of these; trust
  levels, review and spot audits are the mitigations.

## Operational runbook

Common commands:

```bash
# validate the whole repository locally
python -m spb leaderboard validate

# inspect the reference snapshot and its immutable document
python -m spb snapshot show

# render/check the README section (maintainers; CI does this on main)
python -m spb leaderboard render --check
python -m spb leaderboard render --write

# update the reference (manual, maintainer only)
python -m spb snapshot set-reference <release_id> --reason "<why>"
```

Failure modes and fixes:

| Symptom | Cause | Fix |
| --- | --- | --- |
| exit `3`, "reference snapshot not found" / "invalid reference snapshot" | snapshot wiring missing or malformed | create/fix `catalog/reference-snapshot.json` and its snapshot document |
| exit `3`, "missing submission schema" | `leaderboard/schema.json` missing | restore it; do not weaken the schema to accept a submission |
| validation error "does not match snapshot ..." | wrong revision, stale task ids, or mixed snapshot results | fix the submission; never edit the snapshot |
| validation error "expected ... (x/y)" | arithmetic error in reported metrics | recompute from `task_results` |
| warning "does not validate this submission ... self-reported" | report/revision/task-results mismatch | regenerate the report or leave the row self-reported |
| warning "has no corresponding submission" / "no submission with id" | stale report or verification | delete the stale file/entry or restore the submission |
| `render --check` exit `1` | README section stale after a merge or reference change | run `render --write`, commit `README.md` |
| render fails on markers | README markers missing/duplicated/out of order | restore exactly one `<!-- BEGIN LEADERBOARD -->` / `<!-- END LEADERBOARD -->` pair |

Removing a submission: delete its `submissions/<id>.json` (and report/verification
files) in a pull request; history remains in git. Do not reuse a deleted
`submission_id` for a different run.

## Limitations

- The leaderboard is not a certified benchmark result, not a peer-reviewed
  ranking and not a statement about a model provider.
- No paid rollouts are run or funded by maintainers; `artifact-validated` is an
  evidence check, not an autonomous re-run.
- The reference snapshot is a moving target across releases, but each row is
  always tied to the immutable snapshot in its submission.
- CI cannot verify truth, and the leaderboard documents this openly rather than
  implying a guarantee it cannot enforce. Researchers should inspect the linked
  evidence and the protocol before citing a row.

## Native Harbor Hub leaderboard

Harbor Hub 0.28 has a native curated-leaderboard feature
(`harbor hub leaderboard ...`) that associates rows with fixed dataset
versions. We investigated it and kept the GitHub README table as the canonical
board for now: the native board requires owner-side row curation, does not
compute scores from trials, and would duplicate the review/evidence workflow
already implemented here. The native dataset is linked from the README so
researchers can still compare runs through Harbor Hub. A native board can be
created later from the same reviewed submissions without changing the protocol.
