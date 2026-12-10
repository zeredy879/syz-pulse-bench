# Community leaderboard operations

The leaderboard is a researched, community-run comparison, not a hosted
evaluation service. Maintainers do not run paid model rollouts. Every row points
at an immutable dataset snapshot and public evidence.

## Submission lifecycle

1. A contributor runs protocol v1 against the snapshot named by
   `catalog/reference-snapshot.json`.
2. They add `leaderboard/submissions/<submission_id>.json` and, if they want
   artifact validation, open a pull request with a concise evidence note.
3. Pull request CI runs `python -m spb leaderboard validate` with no secrets and
   no network. It checks the schema, immutable snapshot membership, task ids,
   binary rewards, pass@1 arithmetic and evidence URL shape.
4. A maintainer reviews the report and may add
   `leaderboard/reports/<submission_id>.json` after checking the submitted
   result artifact. A matching maintenance report promotes the row to
   `artifact-validated`.
5. On a push to the default branch, `leaderboard.yml` validates and regenerates
   the section between the README markers. The workflow never executes
   submitted code and never fetches submitted URLs.

## Trust levels

| Level | Meaning | How it is assigned |
| --- | --- | --- |
| `self-reported` | The submitter reported the result. | Default for a valid submission. |
| `artifact-validated` | A maintainer inspected a result artifact and checked the task-level rewards against the snapshot. | A matching `leaderboard/reports/<submission_id>.json` exists and validates. |
| `independently-reproduced` | A separate evaluator reproduced the run on the same snapshot and protocol. | A maintainer-controlled entry in `leaderboard/verifications.json`. |

A schema-valid submission is not proof that a rollout happened. Trust labels
describe what was checked, not a guarantee. Never infer a score from a missing
row, and never display a missing result as zero.

## Snapshot policy

The README table is intentionally scoped to one designated reference snapshot.
Results for other historical snapshots remain in `leaderboard/submissions/` and
are validated, but they are not mixed into the reference ranking.

When a new snapshot should become the reference, a maintainer deliberately runs:

```bash
python -m spb snapshot set-reference <release-id> --reason "leaderboard v2"
python -m spb leaderboard validate
python -m spb leaderboard render --write
```

The README and `catalog/reference-snapshot.json` change in one reviewed commit.
A scheduled release never moves the reference automatically.

## Security boundaries

- Pull request validation uses the read-only workflow token, no repository
  secrets, no network calls and no execution of submitted files.
- Evidence URLs are checked only for shape (`https://`). CI does not fetch them,
  which avoids SSRF and untrusted-content parsing. A maintainer performs the
  artifact inspection.
- Do not add executable content to `leaderboard/`. Reports are JSON only.
- The benchmark's public syzbot origin means contamination cannot be ruled out.
  The protocol forbids oracle lookup, reference-solution retrieval, task-specific
  hardcoding and undisclosed human intervention, but these restrictions are not
  perfectly enforceable.

See [leaderboard/README.md](../leaderboard/README.md) for the submission format
and [leaderboard/protocol.md](../leaderboard/protocol.md) for the evaluation
rules.
