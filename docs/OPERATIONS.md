# Operating Syz Pulse Bench

Syz Pulse Bench is a living, runtime-verified Linux kernel reproduction benchmark. It captures
syzbot crashes with a C reproducer and an exact prebuilt kernel/disk pair, archives those bytes
before syzbot deletes them, and publishes generic Harbor tasks whose only grading signal is whether
the agent's own C PoC makes the archived kernel emit the recorded crash signature. There is no
server and no build farm: durable state is a git-committed catalog plus two Hugging Face dataset
repositories, and GitHub Actions runs the pipeline. Capture/release design is in
[WORKFLOW.md](WORKFLOW.md), task packages and export in [HARBOR.md](HARBOR.md).

## 1. Durable state and the rules that follow

| Surface | What it is | Where it lives | Written by |
| --- | --- | --- | --- |
| Task catalog | Append-only JSON Lines, one immutable record per captured task | `catalog/tasks.jsonl` | `capture.yml` |
| Screening log | Append-only JSON Lines of accepted/rejected inspections | `catalog/screens.jsonl` | `capture.yml` |
| Release manifest | Active task set plus each package digest | `catalog/release.json` and the bench dataset | `release.yml` |
| Retired overlay | Task id → free-form reason | `catalog/retired.json` (operator-managed) | humans |
| Artifact archive | Kernel/disk/vmlinux/mount bytes, texts, C oracle | `zeredy879/syz-pulse-bench-artifacts` (evaluation-only) | `capture` |
| Bench distribution | Harbor packages, `release.json`, catalog copy, README | `zeredy879/syz-pulse-bench` | `release` |

**The catalog is append-only** (never edited or deleted, only retired). **Archived bytes are
immutable** (pinned by SHA-256). **The release manifest is the active set** (a task exists for
consumers only while `release.json` lists it). **Retiring is manifest-only** (archives and
packages stay downloadable; nothing prunes).

## 2. What runs, and when

| Workflow | Trigger (UTC) | Job permissions | Writes | Purpose |
| --- | --- | --- | --- | --- |
| `capture.yml` | every 6 h at `:17`; manual | `contents: write` | catalog + artifact dataset | Screen syzbot feeds, archive assets, upload, append records |
| `release.yml` | daily at `06:43`; manual | `contents: write` | manifest + bench dataset | Rebuild changed packages, publish, commit the manifest |
| `audit.yml` | Monday `05:41`; manual | `contents: read` | nothing | Verify catalog ↔ archive ↔ packages; optionally re-hash assets |
| `ci.yml` | push / PR; manual | `contents: read` | nothing | Offline unit tests, byte-compile, catalog validation |

Scheduled and write jobs run only on the default branch of the canonical `github.com` repository;
a fork inherits the workflows but no `HF_TOKEN`, so it stops at the credential check before touching
syzbot or Hugging Face. `capture` and `release` share a job-level concurrency group
(`spb-catalog-write`) so they never push at once, and workflow-level groups keep duplicate runs from
overlapping. Read-only jobs request `contents: read`; write jobs check out with
`persist-credentials: false` and install the narrow `contents: write` token via
`gh auth setup-git` only for the push. A rejected push is retried by rebasing onto the new tip,
never by force-pushing; a failed upload or CLI run aborts before the commit, and a run that
appended nothing ends with a "no catalog change" notice instead of a failure.

## 3. First-time setup

* **Tooling.** Python 3.11+ and the GitHub CLI as a repository admin; `python -m pip install .`,
  `python -m spb --version` prints `3.0.0`, the unit tests are green, and `python -m spb catalog`
  reports the committed task count (zero on a fresh repository).
* **GitHub.** Settings → Actions → General → Workflow permissions must allow write for the two
  write jobs; if `main` is protected, add `github-actions[bot]` as a bypass actor or pushes fail
  with `Resource not accessible by integration`.
* **Hugging Face.** Create `zeredy879/syz-pulse-bench` (public distribution) and
  `zeredy879/syz-pulse-bench-artifacts` (archive; label it evaluation-only), or let the first
  publisher create them; create one token with write access to both and run
  `gh secret set HF_TOKEN --repo zeredy879/syz-pulse-bench`.
* **Configuration.** Repository ids live in `config/capture.toml`; `[capture]` sets per-run caps
  (`max_tasks_per_run = 6`, `max_inspections_per_run = 60`, `max_download_bytes = 4 GiB`, seven-day
  re-screening) and `[verifier]` task-package timeouts. Nothing there is a secret.
* **Bootstrap.** The repository starts with no catalog: run one small capture, then release, then
  audit:

```sh
gh workflow run capture.yml --repo zeredy879/syz-pulse-bench -f max_tasks=2 -f max_inspections=20
gh run watch --repo zeredy879/syz-pulse-bench
gh workflow run release.yml --repo zeredy879/syz-pulse-bench
gh workflow run audit.yml --repo zeredy879/syz-pulse-bench
```

`release.yml` skips itself until `catalog/tasks.jsonl` exists, and `audit.yml` checks locally until
`catalog/release.json` exists, so schedules are safe on a fresh repository.

## 4. Daily, weekly and manual operation

The normal week needs no humans: capture four times a day, release once a day, audit once a week,
CI on every push. Routine checks are `gh run list --repo zeredy879/syz-pulse-bench --limit 20`,
`python -m spb catalog` and `git log --oneline -10 -- catalog/`.

A capture that captured nothing, a release with no changed packages, and a clean audit are normal.
Because `release` stamps `created_at`, a successful release always commits even when the task set is
unchanged; that daily refresh is expected.

Manual dispatch inputs: `capture.yml -f max_tasks=N -f max_inspections=M` overrides the configured
caps for one run; `release.yml -f dry_run=true` builds and validates every package in memory and
writes nothing (use it before shipping a packaging change); `audit.yml -f verify_assets=false`
does the fast structural audit instead of the scheduled full re-download.

## 5. Running the CLI locally

Install with `python -m pip install .`; the CLI is `python -m spb`. All paths are relative to the
repository root.

```sh
python -m spb capture --dry-run --max-tasks 2 --max-inspections 20  # screen + download, no upload/append
python -m spb capture --max-tasks 2 --max-inspections 20            # real capture; needs HF_TOKEN
python -m spb release --no-upload            # build packages + catalog/release.json, no upload
python -m spb release --dry-run              # build/validate in memory, write nothing
python -m spb export --task spb-<id> --out exported/<id>   # offline Harbor task with embedded assets
python -m spb audit --verify-assets          # full remote audit; exit 3 on findings
python -m spb catalog                        # counts, task ids, crash classes
```

`capture --dry-run` still reads syzbot and downloads assets into the ignored `dist/artifacts`
cache; it uploads nothing and appends no record. **Do not use `capture --no-upload` as a dry run:**
it skips the upload but still appends records that would reference unpublished artifacts. `export`
needs a committed `catalog/release.json` and read access to both datasets; `--package-cache
dist/packages` and `--artifact-cache dist/artifacts` reuse local bytes.

## 6. Inspecting the catalog and the release manifest

A `catalog/tasks.jsonl` record has `schema_version`, `task_id` (`spb-` plus twelve hex characters
derived from issue and kernel commit), `issue`, `feed_status`, `arch`, `kernel_commit`,
`crash_class`, `crash_title`, `target` (serial-console substrings the verifier requires),
`priority`, `captured_at`, plus `assets` and `texts`. `assets` maps `kernel`/`disk`/optional
`vmlinux`/optional `mount_N` to `repo`, `path`, `sha256`, `size`, `md5`, `compression`,
`source_url`; `texts` stores the sanitized report, config and C reproducer
(`oracle/<task_id>.c`).

`catalog/release.json` has `schema_version`, `created_at`, `artifact_repo`, `retired`, `release_id`
(16 hex characters, recomputed every run) and `tasks`, mapping task id to `package`, `path`
(`tasks/<task_id>-<digest12>.tar.gz`), `sha256`, `size`, `active`. The committed file is
authoritative; the bench dataset carries the same bytes after a successful release.

Inspect with `sed -n '1p' catalog/tasks.jsonl | python -m json.tool`, `python -m json.tool
catalog/release.json | head -40`, and `git log --oneline -- catalog/`.

## 7. Retiring a task

Retiring removes a task from the active set on the next release while its archive and package stay
in place; there is no CLI command, the file is the interface. Create or edit
`catalog/retired.json` as a JSON object mapping task id to a reason string:

```json
{"spb-0123456789ab": "asset-unavailable"}
```

Validate (`python -m json.tool catalog/retired.json > /dev/null`), commit through a pull request,
and dispatch `release.yml` (or wait for the daily run). The next manifest records the task under
`retired` and excludes it from `tasks`; remove the entry and release again to un-retire. Audit
lists retired catalog tasks as the warning `N catalog task(s) not released yet` — expected, not a
finding. Never delete catalog lines or dataset files to retire a task.

## 8. Failure recovery and rollback

The ordering is the safety net: `capture` uploads every artifact before appending, the appended
catalog is validated before committing, `release` publishes the dataset before writing the
manifest, and no commit happens until its producing step succeeds.

* **Capture failed or exited 4:** nothing was appended; re-run. Uploaded paths are skipped by size
  and the task id is deterministic.
* **Push failed after a successful capture:** the append exists only on the runner. Download the
  run's `spb-catalog` artifact (7-day retention) and commit its `catalog/` files by hand; a re-run
  only reproduces the append if it captures new material, because already-uploaded files are
  skipped.
* **Release failed or its commit failed:** already-uploaded packages are additive and immutable, so
  simply re-run; the `spb-release` artifact holds a manifest that was written but not committed.
* **A release manifest is wrong:** `git log -1 --format=%H -- catalog/release.json` finds the bad
  commit; `git revert --no-edit <commit>`, push, then dispatch `release.yml` so the dataset copy
  matches the reverted manifest. Older Hugging Face revisions stay readable for pinned consumers.
* **Corrupted catalog line:** revert the offending commit; never hand-edit or force-push
  `catalog/` — `python -m spb catalog` and CI fail loudly on malformed or duplicated records.
* **Missing or mismatched archive blob:** `audit --verify-assets` names the task and artifact path; restore
  those bytes from a retained copy (`dist/artifacts/blobs/<sha256>` or an `spb export` tree) and
  re-run. If unrecoverable, retire the task; there is no automatic repair path, by design.
* **Release failed mid-upload:** the dataset upload is file-by-file (`README.md`, `catalog.jsonl`,
  `release.json`, then `tasks/*`), so a manifest can briefly reference packages still uploading.
  Re-run; until it succeeds, treat the checked-out manifest as the truth.

## 9. Cost, storage and limits

* **Per runtime task:** roughly 250 MB of compressed kernel and disk image, plus a vmlinux of
  0.4–0.65 GB (archive-only, never shipped to the agent) and optional mount images — about
  0.75–1.0 GB in the artifacts dataset. Bench packages are tens of KB, catalog records a few KB,
  and a four-task local capture cache measured 2.8 GiB.
* **Weekly audit:** `--verify-assets` re-downloads and re-hashes every asset, so egress is roughly
  the total archive size and grows with the catalog; the job is capped at 120 minutes (`-f
  verify_assets=false` for a structural check).
* **GitHub Actions:** capture is network bound (rate-paced syzbot reads, up to 4 GiB of assets per
  run within a 90-minute cap); it caches blobs in the ignored `dist/artifacts/` tree and holds
  upload copies in memory, so a six-task batch peaks near 5 GB of disk and RAM (`-f max_tasks=N`
  when in doubt). Release is daily and mostly re-downloads two small materials per task. Public
  repositories' minutes are free; a private mirror should budget hours per month, dominated by the
  audit.
* **Upstream dependency:** syzbot deletes build assets roughly 30 days after a fix, so a task only
  exists once its bytes are archived; nothing is rebuilt in CI and late capture is unrecoverable.

## 10. Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| `HF_TOKEN is not configured` | Secret missing or renamed | `gh secret set HF_TOKEN --repo zeredy879/syz-pulse-bench`; the run stops before downloading |
| HF `401`/`403` or upload errors | Token expired, wrong scope, missing write access | Rotate the token; it needs write access to both datasets |
| `Resource not accessible by integration` on push | Read-only workflow permissions or branch protection | Allow write for Actions, or add `github-actions[bot]` as a bypass actor |
| `Could not push ... after three attempts` | Default branch advanced | Re-run; the append/manifest is in the run artifact |
| `Release finished without writing a new catalog/release.json` | `spb release` failed before writing output | Read the traceback above the error, fix the cause, re-run |
| `duplicate task id in catalog`, JSON parse error | Malformed append was committed | Revert the offending catalog commit; never hand-edit |
| Audit `missing artifact` / `digest mismatch` | Archive bytes deleted or overwritten | Restore the recorded path from a copy, or retire the task |
| Audit `released package missing` | Upload incomplete or package deleted | Re-run the release; packages are deterministic |
| Scheduled run never fires | Repo inactive 60 days, Actions disabled, or workflows not on the default branch | Re-enable Actions and push to the default branch |
| Capture exits 4 on syzbot `429`/5xx | Upstream rate limit or outage | Wait for the next schedule; the client retries and nothing was committed |
| `download-budget` hit or runner disk fills | Batch too large for the runner | Dispatch `-f max_tasks=2`; lower `[capture] max_tasks_per_run` |

## Harbor Hub setup

Native publication is configured by `[harbor]` in `config/capture.toml` and one
GitHub Actions secret.

1. Create a Harbor Hub account and claim the namespace used in
   `config/capture.toml` (default `zeredy879`). Change the namespace and dataset
   name if the account uses a different organization.
2. In the Hub profile settings, create an API key.
3. Add it to the GitHub repository as the secret `HARBOR_API_KEY`.
4. Run the Release workflow manually once. The first run creates the tasks and
   the `latest` plus release id dataset tags.

Until the secret exists, `release.yml` still publishes the Hugging Face side and
records `catalog/harbor-publication.json` with `status = "pending"` and
`credentials-missing`. The audit reports that native publication is pending
rather than claiming success. Add the secret and rerun Release to sync the same
snapshot; task packages are idempotent and already uploaded versions are skipped.

The release workflow installs the pinned `harbor==0.28.0` CLI. Do not change the
pin without checking the publication API and the `dataset.toml` schema against
the upstream release notes.

## Snapshots and the reference snapshot

Every release creates `catalog/snapshots/<release-id>.json`. The file records
task membership, Harbor content digests, package hashes, artifact hashes and the
verifier revision. Snapshot files are immutable.

`catalog/reference-snapshot.json` selects the snapshot used for the README
leaderboard and for comparable evaluation. A new release does not move the
reference automatically. To promote a snapshot deliberately:

```sh
python -m spb snapshot show
python -m spb snapshot set-reference <release-id> --reason "leaderboard v2"
```

Then update the leaderboard section and commit the reference and rendering.

## Leaderboard operations

Submissions live in `leaderboard/submissions/`; optional evidence lives in
`leaderboard/reports/`. Pull request CI validates schemas, snapshot membership,
task results and metric arithmetic without secrets or network. A main-branch
push regenerates the README section deterministically and commits it if it
changed. The workflow never runs submitted URLs or executes submitted code, and
never calls a paid inference API.

### Forced Harbor verification

The Release workflow has a manual `republish_harbor` input. It forces the
publication and read-back verification even when the local state is already
`synced`; useful after a Harbor API incident or when validating a new pinned
Harbor version. It is idempotent for identical content: existing task versions
are skipped and the same dataset content does not need a new revision. Do not
use it to move the `spb-<release>` tag.
