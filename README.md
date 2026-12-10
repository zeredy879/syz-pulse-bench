<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img src="assets/banner-light.svg" alt="Syz Pulse Bench — real syzbot crashes, exact archived kernel builds, one binary reward" width="900">
</picture>

### Real kernel crashes, reproduced against the exact build that found them.

<sub>[**Bench dataset**](https://huggingface.co/datasets/zeredy879/syz-pulse-bench) · [**Artifacts archive**](https://huggingface.co/datasets/zeredy879/syz-pulse-bench-artifacts) · [**Workflow docs**](docs/WORKFLOW.md) · [**GitHub Actions**](https://github.com/zeredy879/syz-pulse-bench/actions)</sub>

</div>

---

Syz Pulse Bench is a runtime-only Linux kernel reproduction benchmark built
from real syzbot crashes. Capture keeps the bugs that have a C reproducer and an
exact prebuilt kernel/disk pair, archives every byte syzbot will eventually
delete — kernel, disk, vmlinux, report, config, original reproducer — and
releases them as generic Harbor tasks. The agent gets the report, config, exact
build and an offline sandbox, and must write `/app/poc.c`. The only score is a
QEMU boot of the archived build: reward `1` iff the target crash signature
appears after the run marker, `0` otherwise — no static grader, no LLM judge, no
prose scoring, no leaderboard.

The corpus is living: capture keeps appending, while the released active set is
whatever `catalog/release.json` selects. It is small by design; the authoritative
count is `python -m spb catalog`, not a number frozen here. GitHub Actions drives
the schedule and Hugging Face holds the bytes — no server, no build farm.

## How it works

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/pipeline-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/pipeline-light.svg">
  <img src="assets/pipeline-light.svg" alt="Two-line Syz Pulse Bench pipeline: capture syzbot crashes into an archive and catalog; release them as Harbor tasks, a bench dataset and a release manifest" width="940">
</picture>
</p>

**Capture** sweeps the open and fixed feeds, keeps only bugs that pass the hard
gates (C reproducer, x86_64, report/config, matched kernel/disk build), ranks
survivors by crash class, freshness and de-duplication, downloads every needed
byte, verifies size and MD5 against syzbot's metadata, stores the bytes by
SHA-256 in the artifacts dataset, and appends one immutable record to
`catalog/tasks.jsonl`.

**Release** never talks to syzbot. It renders each catalog record into a generic
Harbor package, uploads changed packages to the bench dataset, and writes
`catalog/release.json` with the active set. Retiring a task edits the manifest
only; bytes and packages are never deleted.

`capture.yml` runs every six hours, `release.yml` daily, `audit.yml` weekly and
`ci.yml` on every push; the weekly audit re-checks catalog, archives and released
packages.

## Why this is different

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>The exact build is the oracle.</strong><br>
      There is no patch, no rubric and no human reference answer. The archived
      kernel either emits the recorded crash signature or it does not.
    </td>
    <td width="50%" valign="top">
      <strong>Archived before syzbot deletes it.</strong><br>
      syzbot removes build assets roughly a month after the bug is closed.
      Capture verifies size and MD5 while the URLs are live, stores the bytes by
      SHA-256, and pins every digest in the catalog.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>One verifier, no judge.</strong><br>
      The same generic verifier grades every task: compile <code>/app/poc.c</code>,
      boot the archived pair, print the marker, run the PoC, search the serial
      log after that marker. No static analysis, no model scores.
    </td>
    <td width="50%" valign="top">
      <strong>Release is a manifest, not a rewrite.</strong><br>
      Catalog records are append-only and packages are content-addressed.
      Retiring a task removes it from the active set in
      <code>catalog/release.json</code>; nothing is deleted or rewritten.
    </td>
  </tr>
</table>

## Inside one task

Every released task has the same shape; only the archived bytes and target tokens change.

```text
/app                              # agent container, no network
├── README.txt                    # inventory of the environment
├── crash_report.txt              # sanitized syzbot observation
├── kernel_config.txt             # config of the failing build
├── assets/<sha256>               # exact kernel image + boot disk image
├── run_poc.py                    # boots the build locally, same QEMU path
└── poc.c                         # deliverable — create this file
```

The agent receives no reference solution, no original `repro.c` and no
`vmlinux`. The original C reproducer and `vmlinux` stay in the evaluation-only
artifacts dataset for audit and reference.

**Deliverable.** Exactly one file, `/app/poc.c`, compiled as:

```sh
x86_64-linux-gnu-gcc -static -O1 -lpthread poc.c -o poc
```

**Verifier flow** — `tests/test.sh` runs `tests/poc_runner.py`:

1. Load `fixtures.json`: target tokens, asset digests, timeouts.
2. Compile `/app/poc.c`; a missing or uncompilable file is reward `0`.
3. Check the archived kernel and disk against their recorded size and SHA-256.
4. Boot the exact pair under QEMU (TCG, snapshot disk, no network), wait for
   init, and mount `/proc`, `/sys`, `/dev`, a writable `/tmp` and the PoC share.
5. Print `SPB-POC-RUN` on the serial console, then execute the PoC as root.
6. Reward is `1` iff every required target token appears after the marker;
   otherwise `0`. A boot failure is an infrastructure error, not a zero.

## Quickstart

```sh
python3 -m pip install .
export HF_TOKEN=...                 # needed only when publishing

python -m spb catalog               # live count and captured task IDs
python -m spb capture --upload      # capture, archive, append the catalog
python -m spb release               # build/publish Harbor packages + release.json
python -m spb export --task "$TASK_ID" --out exported/task
python -m spb audit --verify-assets # catalog, archives and released packages
```

- `capture` and `release` publish by default. `--no-upload` runs the same
  pipeline locally without touching Hugging Face (capture still appends the
  local catalog); `capture --dry-run` is completely write-free.
- `export` requires a task that is active in `catalog/release.json` — take
  `TASK_ID` from the `spb catalog` output — and needs build-time network access
  to fetch the archived blobs; `--artifact-cache` and `--package-cache` reuse a
  local copy.
- `HF_TOKEN` is used for publishing and for authenticated downloads; the
  scheduled workflows supply it from repository secrets.

## Limits, stated plainly

- **Runtime tasks only.** A task is tied to the archived build; there is no
  patch, static-analysis or prose variant, and the oracle cannot be re-based.
- **Capture is narrow.** Only bugs with a C reproducer, an x86_64 build, a
  report, a config and matched live assets become tasks; hangs, deadlocks and
  stale assets are rejected. The corpus grows in small bursts, not evenly.
- **One number, no ranking.** The verifier returns `0` or `1`; there is no
  partial credit, no leaderboard and no model-vs-model scoring in this repo.
- **Contamination is not solved.** syzbot is public, so the original C
  reproducer or crash report may exist in model training data. Rollouts run
  offline and reports are sanitized, but training data is not controlled.

## Repository

| Path | Contents |
| --- | --- |
| [`spb/`](spb/) | capture, release, export and audit CLI |
| [`templates/`](templates/) | Harbor task templates and the generic QEMU verifier |
| [`config/capture.toml`](config/capture.toml) | gates, caps and verifier timeouts |
| `catalog/` | append-only `tasks.jsonl` / `screens.jsonl` and the release manifest |
| [`docs/WORKFLOW.md`](docs/WORKFLOW.md) | the full lifecycle and automation schedule |
| [`assets/`](assets/) | the light/dark brand assets used on this page |

## License

Benchmark artifacts in this repository — catalog records, task packages,
verifier, documentation and brand assets — are released under the **MIT
license**. Captured Linux kernel code and kernel images are
**GPL-2.0-or-later** or under their upstream terms; syzbot reports, configs and
disk images retain their original upstream terms.

<sub>Issues and task requests: [github.com/zeredy879/syz-pulse-bench](https://github.com/zeredy879/syz-pulse-bench).</sub>
