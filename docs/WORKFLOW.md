# Workflow

The benchmark is deliberately two lines.

## Capture

```text
syzbot feeds
  → hard gates: C reproducer, x86_64, report/config, matched kernel/disk
  → priority: crash class, freshness, deduplication
  → download kernel/disk/vmlinux/mount + sanitized materials
  → verify size/MD5 from syzbot, store bytes by SHA-256
  → upload to the artifacts dataset
  → append one immutable record to catalog/tasks.jsonl
```

The catalog record contains everything needed by the release line and by audit.
Nothing in a task is fetched from syzbot after capture.

## Release

```text
catalog + archived materials
  → generic Harbor task package (instruction, environment, tests, fixtures)
  → upload changed packages to the bench dataset
  → write catalog/release.json with the active task set
```

Packages reference artifacts by content hash. A released package can be run by
any Harbor harness with build-time network access; `spb export` embeds the
exact blobs for a fully offline task. The original syzbot C reproducer stays in
the artifacts dataset as the oracle for audit/reference and is never part of the
agent environment.

## Lifecycle

- A task is immutable once captured.
- Artifact bytes are immutable and content-addressed.
- Retiring a task updates the release manifest only; archives and packages stay.
- Weekly audit re-downloads artifacts/packages and re-hashes them.

## Automation

- `capture.yml`: every 6 hours, capture high-priority new crashes, upload
  artifacts, commit the catalog.
- `release.yml`: daily, rebuild changed Harbor packages and publish the release
  manifest.
- `audit.yml`: weekly, verify catalog ↔ artifacts ↔ packages.
- `ci.yml`: offline tests on every push.

## Harbor Hub publication and snapshots

The release line has three durable outputs that must all refer to the same
release id:

1. `catalog/release.json`: active task membership and package digests;
2. `catalog/snapshots/<release-id>.json`: immutable snapshot with task,
   Harbor digest, artifact digest and verifier revision;
3. `catalog/harbor-publication.json`: current Harbor Hub publication state.

A release id is content-addressed. A scheduled run that finds the same task
packages and configuration is a no-op: it does not rewrite the release
manifest, publish a duplicate Harbor dataset revision or create a new
snapshot. `latest` tracks the active release; the release id tag never moves.

Publication is retryable and recorded before a run can fail. If Hugging Face
succeeds and Harbor is unavailable or unauthorized, the state is `pending`, the
snapshot and recovery copy are committed, and the next release retries without
rebuilding or re-uploading task packages. Only a Harbor API confirmation sets
the state to `synced`.

See [HARBOR.md](HARBOR.md) for the dataset layout, authentication, versioning
and runtime compatibility notes.

## Automation

| Workflow | Schedule | Responsibility |
| --- | --- | --- |
| `capture.yml` | every 6 hours | capture, archive, catalog commit |
| `release.yml` | daily | Hugging Face release, Harbor snapshot, publication state |
| `audit.yml` | weekly | catalog ↔ artifacts ↔ packages ↔ Harbor/snapshot consistency |
| `leaderboard.yml` | PR and main push | validate submissions, render README leaderboard |
| `ci.yml` | push/PR | offline unit and contract tests |
