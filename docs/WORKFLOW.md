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
