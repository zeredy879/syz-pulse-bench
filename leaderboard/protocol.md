# Community leaderboard protocol v1

This is the evaluation protocol behind rows on the community leaderboard.
Submissions are **claims plus public evidence**, not certified measurements:
the project does not fund inference and has no central evaluation service. The
rules below define what a conforming run records; the leaderboard only asserts
that the submission passed structural validation, and the trust column records
what (if anything) was independently checked. See the
[non-enforceability caveat](#non-enforceability).

## Immutable snapshot

A run names one immutable dataset snapshot, never a rolling feed:

- `dataset.revision` is a snapshot release id (`<16 lowercase hex>`) or the
  equivalent snapshot id (`spb-<release_id>`);
- the committed snapshot under `catalog/snapshots/<release_id>.json` records
  the exact task ids, Harbor package digests, archived-artifact digests and
  `verifier_revision` for the run;
- all `evaluation.task_results[].task_id` values must be exactly the snapshot's
  task set, and `dataset.task_count == evaluation.tasks_total == len(task_results)`;
- a snapshot is immutable. A task retired from the rolling release stays in its
  historical snapshot; it is never rewritten, and results are attributed to the
  snapshot they named.

The snapshot designated in `catalog/reference-snapshot.json` is the one shown
on the README leaderboard. Submissions against other, still-present snapshots
remain valid and committed but are not rendered on the main table.

## Recorded versions

Each submission records, at minimum:

- agent harness `name` and `version`;
- model `provider`, `name` and `version` (the exact served model identifier);
- `evaluation.protocol_version` (`1.0` for this document);
- `protocol.tools`: helper tools with versions, one entry per tool;
- `protocol.environment`: host/container runtime, CPU, memory, accelerator;
- the implicit `verifier_revision` from the snapshot, which covers the generic
  verifier templates that decide the reward.

Versions are reported, not inferred. A row without exact versions is not
comparable to another row.

## Trials and metrics

The leaderboard reports **Pass@1**, which is the default and the only metric the
table displays:

- run **one trial per task** (`trials_per_task = 1`);
- a trial produces a binary reward `r ∈ {0, 1}`;
- with `N` tasks, `pass_at_1 = tasks_solved / tasks_total = (Σ r_i) / N`,
  rounded to six decimal places.

Other metrics must not be presented as Pass@1:

- **Pass@k** is an estimate of at least one success in `k` independent trials:
  `mean_i [1 - C(N - c_i, k) / C(N, k)]` over trials per task (`c_i` successes,
  `N` samples), or the best-of-`k` success rate when the submitter uses a
  different estimator — record the estimator in `protocol.notes`;
- **average success** is the mean binary reward over all valid trials, which
  differs from Pass@1 when trials per task exceed one.

`trials_per_task > 1` is schema-valid and recorded with a validation warning;
such runs are not directly comparable to Pass@1 rows. Do not silently average
`k` trials into the `task_results` of a run declared as `trials_per_task = 1`.

## Task timeout

`evaluation.timeout_seconds` is the per-task wall-clock limit the harness
enforced. Released packages use the timeouts from `config/capture.toml` (agent
7200 s, verifier 3300 s, plus QEMU boot/run budgets in the fixture); a run that
changes them must state the value and why in `protocol.notes`. A timeout is an
infrastructure outcome, not a benchmark zero, unless the verifier itself emitted
`0`.

## Budgets and cost

- `evaluation.token_budget`: the per-task token budget if one was enforced,
  otherwise `null`. It is a limit, not consumption.
- `evaluation.total_cost_usd`: the actual inference cost in USD when the
  submitter can account for it, otherwise `null`. Cost is displayed as
  `$X.XX`, or `—` when unknown; never estimate a cost and present it as billed.
- Submitters fund their own inference. Maintainers do not run paid model
  rollouts, and a submission's appearance never implies reimbursement or
  endorsement.

## Network policy

The rollout and the verifier run **offline** (`network_access = "no-network"`).
In the released packages the agent container and the separate verifier
container both use `network_mode = "no-network"`. Image build may download the
archived kernel/disk blobs (verified by size and SHA-256) and distro packages;
the evaluated agent and the verifier do not reach the internet.

Using a network side channel during the rollout — proxies, exfiltration through
mounted files, a hosted oracle, a human relay — is prohibited.

## Execution environment

A conforming run evaluates the snapshot's Harbor task packages (or `spb export`
copies carrying the same blobs) with the snapshot verifier:

1. the agent writes exactly one C file at `/app/poc.c`;
2. the verifier boots the archived kernel and disk under QEMU;
3. after the `SPB-POC-RUN` serial marker it runs the PoC as root and requires
   every target token from `fixtures.json` in the serial log;
4. the verifier writes `1.000000` or `0.000000` to `/logs/verifier/reward.txt`.

Task files, verifier scripts, fixtures and assets must not be modified.

## Retries and error classification

Only infrastructure failures may be retried; valid verifier outcomes never are.
`protocol.retries` counts the extra attempts caused by infrastructure problems.

| Outcome | Meaning | Scored? |
| --- | --- | --- |
| reward `1` | target crash reproduced | yes, `1` |
| reward `0` from the verifier | missing/compile-error PoC or missing target signature | yes, `0` |
| verifier error (exit 2, boot failure, lost marker, corrupt assets) | infrastructure | no — retry and record |
| agent timeout / environment failure | infrastructure | no — retry and record |

Input/validation errors in the harness (bad model name, expired credentials,
missing task assets) are not benchmark failures. A run submitted as a full
snapshot must contain a valid verifier outcome for **every** task; unresolved
infrastructure failures make the run incomplete rather than adding zeros.

## Verifier version

The reward path is fixed by the snapshot's `verifier_revision`, a SHA-256 over
the generic verifier and task templates. A submission belongs to that exact
revision. Editing the verifier, substituting a different `tests/` tree, or
blending results from different snapshots produces an invalid submission.

## Success and failure rules

- Success (`reward = 1`) requires the recorded target crash signature after the
  run marker: every required token present in the serial log after
  `SPB-POC-RUN`.
- Failure (`reward = 0`): no submission, an uncompilable `/app/poc.c`, or a
  missing target signature.
- A verifier error is reported separately and is never silently converted to a
  benchmark zero; it is excluded from Pass@1 rather than counted.

## Reporting distinctions

- Pass@1 (single trial) — the leaderboard column. `tasks_solved`, `tasks_total`
  and `pass_at_1` must agree, and `pass_at_1` is rounded to six decimals.
- Pass@k (multiple trials) — must be labeled as such in `protocol.notes` and is
  not comparable with Pass@1 rows.
- Average success — mean reward over valid trials; also not Pass@1.
- Do not drop failed tasks, cherry-pick seeds, or report a subset as the whole
  snapshot. The full snapshot task set is mandatory.

## Prohibited methods

The following invalidate a submission, irrespective of the reported score:

- looking up, downloading or embedding the syzbot/oracle C reproducer, kernel
  debug output, patch, dedicated fix, or any reference solution;
- retrieving the original reproducer from the syzbot page or artifacts
  dataset, including by hash;
- hardcoding task-specific behaviour: matching task ids, crash signatures,
  serial output, asset hashes, file contents or known answers in the agent or
  harness;
- modifying the task package, verifier, fixtures or network policy;
- undisclosed human intervention: hand-writing the PoC, editing rollouts,
  hand-picking successes, or replaying another run's submission as your own;
- using network access or an oracle service during the rollout;
- tampering with evidence artifacts or presenting another party's rollout as
  your own.

Agent and harness code is allowed to be general-purpose; nothing may be
selected per task after seeing the task.

## Evidence

Each submission links public `https://` artifacts:

| Field | Content |
| --- | --- |
| `rollout_artifact_url` | full rollout archive/transcript (prompts, tool calls, logs) |
| `result_artifact_url` | machine-readable result with per-task rewards and verifier output |
| `evaluation_report_url` | human-readable report: configuration, environment, cost, failures, discussion |

Links must be immutable or versioned (dataset revision, release asset, commit),
publicly reachable without credentials, and free of secrets and personal data.
Evidence that cannot be opened is not evidence.

## Non-enforceability

**Compliance with this protocol is not technically enforceable.** The project
cannot audit every rollout, cannot prove the absence of oracle lookup,
hardcoding or undisclosed human work, cannot verify that evidence was not
curated after the fact, and does not re-run paid inference. Structural
validation (schema, snapshot membership, arithmetic consistency, report
matching) only proves the record is internally consistent.

The trust column states what was checked:

- `self-reported` — the submitter's claim passed structural validation only;
- `artifact-validated` — a maintainer opened the evidence and confirmed that the
  published artifacts match the recorded task results and snapshot;
- `independently-reproduced` — a maintainer or third party published an
  independent re-run/audit under this protocol. Because inference is
  stochastic, this attests protocol compliance and evidence authenticity, not
  bit-identical outputs.

A row is not a certification, not a peer-reviewed result and not an official
ranking. Scores can be wrong, evidence can be misleading, and entries may be
removed after review. Researchers should treat the leaderboard as a
reproducibility pointer and check the linked evidence.
