# Community leaderboard

Syz Pulse Bench evaluation is community-run. The project does not fund inference,
does not host a central evaluation service, and does not accept paid API
credits. Anyone who runs a snapshot can submit a result through a pull request;
the evidence is public, the procedures are written down, and the maintainers
record how much (if anything) they verified.

- [Protocol v1](protocol.md) — the evaluation rules.
- [docs/LEADERBOARD.md](../docs/LEADERBOARD.md) — operator notes, validation
  rules and trust-level policy.
- [schema.json](schema.json) — the submission contract (JSON Schema draft
  2020-12). [report-schema.json](report-schema.json) is the maintainer-side
  artifact-validation report contract.
- The rendered table lives in the [repository README](../README.md) between the
  `<!-- BEGIN LEADERBOARD -->` / `<!-- END LEADERBOARD -->` markers. Never edit
  that section by hand.

## Directory layout

| Path | Purpose |
| --- | --- |
| `schema.json` | Submission schema; one JSON document per row. |
| `report-schema.json` | Local artifact-validation report schema (maintainer side). |
| `protocol.md` | Protocol v1: snapshots, trials, budgets, evidence, prohibitions. |
| `README.md` | This guide. |
| `submissions/<submission_id>.json` | One submission per file; the filename must equal `submission_id`. |
| `reports/<submission_id>.json` | Maintainer-controlled artifact-validation report. A matching report promotes the row to `artifact-validated`. |
| `verifications.json` | Maintainer-controlled list of independently reproduced submissions; empty until someone independently reproduces a run. |
| `generated/` | Derived artifacts produced by maintainer tooling (safe to regenerate, never evidence, never hand-edited). The README section itself is rendered directly into the README. |

## Quick start

1. **Pick the immutable reference snapshot.** The table at the top of the README
   shows `snapshot_id`, and [`../catalog/reference-snapshot.json`](../catalog/reference-snapshot.json)
   names the release id and the `catalog/snapshots/<release_id>.json` document.
   `latest` or any rolling tag is not acceptable for a submission.
2. **Run the evaluation protocol.** Use the released Harbor tasks for that
   snapshot (native Harbor Hub dataset or the Hugging Face packages), or export
   a fully offline task set:

   ```bash
   harbor run -d zeredy879/syz-pulse-bench@<snapshot-id> \
     --agent <agent> --model <model>
   ```

   One trial per task, offline agent and verifier, exactly as described in
   [protocol.md](protocol.md). Record the versions, environment, cost and any
   retries you needed.
3. **Publish the evidence.** Upload the rollout archive, the machine-readable
   per-task result, and a human-readable evaluation report to stable public
   `https://` locations (Hugging Face dataset revision, GitHub release asset,
   archived gist, …). No secrets, no private links.
4. **Add one submission file** at
   `leaderboard/submissions/<submission_id>.json` using the format below, and
   open a pull request. Do not add or edit files under `reports/` or
   `verifications.json`: those are maintainer-controlled.
5. **Run the validator locally** before pushing:

   ```bash
   python -m spb leaderboard validate
   ```

   CI runs the same command read-only on every pull request that touches the
   leaderboard.

## Submission format

The values below are placeholders. `reward` is binary; the sample rewards are
schema values, not a reported result. Replace every placeholder with your own
measurements.

```json
{
  "schema_version": "1.0",
  "submission_id": "<lowercase-slug>",
  "submitted_at": "<YYYY-MM-DDTHH:MM:SSZ>",
  "submitter": "<github-handle-or-name>",
  "agent": {
    "name": "<harness-name>",
    "version": "<harness-version>"
  },
  "model": {
    "provider": "<model-provider>",
    "name": "<model-name>",
    "version": "<served-model-version>"
  },
  "dataset": {
    "name": "zeredy879/syz-pulse-bench",
    "revision": "<release-id>",
    "task_count": <task-count>
  },
  "evaluation": {
    "protocol_version": "1.0",
    "trials_per_task": 1,
    "timeout_seconds": <per-task-timeout-seconds>,
    "token_budget": <token-budget-or-null>,
    "network_access": "no-network",
    "tasks_solved": <tasks-solved>,
    "tasks_total": <task-count>,
    "pass_at_1": <tasks-solved-divided-by-task-count-rounded-to-6-decimals>,
    "total_cost_usd": <cost-in-usd-or-null>,
    "task_results": [
      {"task_id": "<task-id>", "reward": 1},
      {"task_id": "<task-id>", "reward": 0}
    ]
  },
  "evidence": {
    "rollout_artifact_url": "https://<stable-public-rollout-archive>",
    "result_artifact_url": "https://<stable-public-result-json>",
    "evaluation_report_url": "https://<stable-public-report>"
  },
  "protocol": {
    "tools": ["<tool-name> <tool-version>"],
    "retries": 0,
    "environment": "<host, container runtime, CPU, memory, accelerator>",
    "notes": "<estimator, deviations, anything a reviewer needs>"
  }
}
```

Requirements enforced by the validator (see
[`docs/LEADERBOARD.md`](../docs/LEADERBOARD.md) for the full list):

- `submission_id` is a lowercase slug and equals the filename stem;
- `dataset.revision` resolves to a committed immutable snapshot under
  `catalog/snapshots/`;
- `dataset.task_count == evaluation.tasks_total == len(task_results)`, and the
  task ids are exactly the snapshot's task set with no duplicates;
- every `reward` is `0` or `1`;
- `tasks_solved` equals the sum of rewards and
  `pass_at_1 == round(tasks_solved / tasks_total, 6)`;
- `network_access` is `"no-network"`, and all three evidence URLs are public
  `https://` links;
- no unknown fields. A submission that declares its own trust level is
  rejected; trust is assigned by review.

## Trust levels

Trust is **assigned by maintainers**, never claimed by a submission:

| Level | Meaning | How it is assigned |
| --- | --- | --- |
| `self-reported` | The record passed structural validation; nothing was inspected. This is the floor for every valid submission. | Automatic. |
| `artifact-validated` | A maintainer opened the evidence and confirmed that the published artifacts match the recorded task results and snapshot. | A matching `reports/<submission_id>.json` is committed by a maintainer after review. |
| `independently-reproduced` | Someone other than the submitter independently ran or audited the evaluation under protocol v1 and published a report. | An entry in `verifications.json` with a public verification report URL. |

`artifact-validated` does not mean the maintainers re-ran the model rollouts:
there is no budget for paid inference. It means the evidence was opened,
compared with the claimed per-task results, and found consistent with the named
snapshot. `independently-reproduced` attests an independent re-run/audit, not
bit-identical outputs (model inference is stochastic).

### Artifact-validation reports

A report is written by a maintainer at
`leaderboard/reports/<submission_id>.json`. It must validate against
[`report-schema.json`](report-schema.json) and match the submission's snapshot
revision, task results and metrics; otherwise the row stays `self-reported` and
the validator prints a warning explaining the mismatch. Example shape:

```json
{
  "schema_version": "1.0",
  "submission_id": "<submission-id>",
  "generated_at": "<YYYY-MM-DDTHH:MM:SSZ>",
  "evaluator": "<maintainer-or-tool>",
  "dataset_revision": "<release-id>",
  "task_results": [
    {"task_id": "<task-id>", "reward": 1},
    {"task_id": "<task-id>", "reward": 0}
  ],
  "tasks_solved": <tasks-solved>,
  "tasks_total": <task-count>,
  "pass_at_1": <pass-at-1>,
  "artifact_urls": ["https://<evidence-opened-during-review>"],
  "notes": "<what was checked>"
}
```

A Harbor-native per-trial or job result JSON (a `results`/`trials` list, or one
per-trial `result.json`) is also accepted when the task identities and binary
rewards can be extracted. Aggregate job summaries without per-trial task
identities are not accepted.

### Independent reproduction entries

`verifications.json` is maintainer-controlled and empty by default:

```json
{
  "schema_version": "1.0",
  "verifications": [
    {
      "submission_id": "<submission-id>",
      "level": "independently-reproduced",
      "verified_at": "<YYYY-MM-DDTHH:MM:SSZ>",
      "verifier": "<person-or-organisation>",
      "report_url": "https://<published-independent-report>",
      "notes": "<scope of the independent run>"
    }
  ]
}
```

All fields except `notes` are required. Entries for unknown submissions produce
a validation warning; duplicate entries and malformed files fail validation.
The submitter cannot add, or ask a maintainer to add, a verification entry for
their own run: `verifier` must be a different party.

## Evidence rules

- Links must be public, `https://`, and stable: a dataset revision, release
  asset, signed commit, or archived page. Temporary storage is rejected.
- `result_artifact_url` must expose the per-task rewards and verifier outcome
  in a machine-readable form; a screenshot alone is not evidence.
- `rollout_artifact_url` must contain the full trajectory/transcript needed to
  check that the agent did not use a prohibited method.
- `evaluation_report_url` is the human-readable entry point: configuration,
  environment, cost accounting, retries, failures and any deviation from
  protocol v1.
- Do not publish secrets, tokens, private logs, personal data or third-party
  material you cannot redistribute. Kernel images and syzbot reports keep
  their upstream licences.
- A link that maintainers cannot open is not evidence, and cannot upgrade the
  trust level.

## Running the validator and the renderer

The PR job runs only:

```bash
python -m spb leaderboard validate
```

Exit codes: `0` valid, `1` one or more invalid submissions or repository
consistency errors, `3` unrecoverable inputs (missing schema or reference
snapshot). The JSON report on stdout lists every submission with its errors,
warnings and assigned trust level.

The README table is generated on pushes to the default branch of the canonical
repository and committed by the leaderboard workflow:

```bash
python -m spb leaderboard validate
python -m spb leaderboard render --write   # writes only between the markers
python -m spb leaderboard render --check   # nonzero if the section is stale
```

`render --write` replaces only the text between
`<!-- BEGIN LEADERBOARD -->` and `<!-- END LEADERBOARD -->`; all other README
text is left byte-for-byte untouched. The renderer never fabricates a score: it
uses only validated submissions for the designated reference snapshot, sorted by
Pass@1 descending, solved count descending, cost ascending (unknown cost last),
then submission timestamp.

## Review rules

- One submission per pull request is easiest to review; several are fine if
  each is a separate file.
- Do not edit another submitter's submission, a report, `verifications.json` or
  the rendered README section.
- Editing a submission is allowed only to correct non-score metadata (broken
  evidence link, typo in a version). A changed or corrected score needs a new
  `submission_id`.
- Submissions are data only: never commit executables, scripts, archive blobs
  or credentials. Validation and CI never execute or fetch submitted content.
- A submission may be closed or removed if the evidence is missing, the run is
  out of protocol, or the claimed score cannot be reconciled with the evidence.

## Security and privacy

Pull-request CI runs read-only with no secrets, and the workflow only reacts to
paths under `leaderboard/`, `spb/leaderboard.py`, `tests/test_leaderboard.py`
and the snapshot files. Submitted URLs are never fetched by CI; review opens
them manually. Fork pull requests cannot obtain write access, and the
render/commit job runs only on the canonical repository after merge. If you
believe a submission links to malicious or leaked material, open an issue or
contact a maintainer rather than opening the link in a privileged context.

## Licence

Submissions and the leaderboard documents are contributed under the repository's
[MIT licence](../LICENSE). Do not submit evidence you cannot redistribute.
