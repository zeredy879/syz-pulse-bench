# Harbor runtime tasks

Syz Pulse Bench releases **generic Harbor runtime tasks**: one archived syzbot
kernel build per task, one binary reward, and no reference solution. This
document covers the package layout, the reward path, running a task and
`spb export`; capture and release are described in [WORKFLOW.md](WORKFLOW.md).

## What a released package contains

`spb release` renders one deterministic tar.gz per catalog record and uploads it
to the bench dataset as `tasks/<task-id>-<sha12>.tar.gz`, where `sha12` is the
first 12 hex digits of the package SHA-256. `catalog/release.json` records the
active packages and their digests.

```text
task.toml          Harbor schema 1.4 descriptor
instruction.md     agent-facing task statement
environment/       agent container: Dockerfile, fetch_assets.py, run_poc.py,
                   workspace/ (copied to /app), assets/ (.keep only)
tests/             verifier container: Dockerfile, test.sh, poc_runner.py,
                   fixtures.json, fetch_assets.py, assets/
```

The package is pointer-only: it never contains kernel, disk, mount or vmlinux
bytes. Those live in the evaluation-only artifacts dataset.

## The task contract

`task.toml` is Harbor schema 1.4. `artifacts = ["/app/poc.c"]` makes Harbor
collect the submission after the agent phase and re-materialize it at the same
absolute path in the verifier. `[environment] network_mode = "no-network"` keeps
the agent offline, while `[verifier] environment_mode = "separate"` gives the
verifier its own container built from `tests/`, also offline via
`[verifier.environment]`. Timeouts from `config/capture.toml` are agent 7200 s,
verifier 3300 s and image build 1800 s, plus 900 s boot / 600 s run in
`tests/fixtures.json`.

## The agent deliverable

The agent writes exactly one file, `/app/poc.c`, compiled with
`x86_64-linux-gnu-gcc -static -O1 -lpthread poc.c -o poc` and run as root in
the archived build. `/app/run_poc.py` boots that build locally so the agent can
iterate offline; the sandbox never contains the original reproducer.

## Where the reward comes from

Harbor runs `tests/test.sh` in the verifier and reads the reward from
`/logs/verifier/reward.txt`. There is no static grader, no prose grader and no
LLM judge. `tests/poc_runner.py` performs one deterministic boot:

1. verify and unpack `/tests/assets/<sha256>` into the QEMU boot pair;
2. compile `/app/poc.c` (a compile failure scores 0);
3. boot the archived kernel with the archived disk under QEMU and wait for the
   shell prompt;
4. send the run marker (`SPB-POC-RUN`) to the serial console, then run the PoC;
5. read the serial log after the marker and require every token in
   `fixtures.json → target.required` (for example `KASAN:` and the crashing
   function) to appear;
6. write `1.000000` or `0.000000` to `/logs/verifier/reward.txt`, plus a
   diagnostic `/logs/verifier/score.json`; console output before the marker is
   ignored, and the reward is binary.

## Running a released package

A released package runs with any Harbor harness that can build Docker images.
The image build is the only step with network access: it installs the toolchain
and `fetch_assets.py` downloads the exact blobs from the artifacts dataset,
verifying size and SHA-256.

```sh
# fetch one package from the bench dataset (hf CLI; older: huggingface-cli)
hf download zeredy879/syz-pulse-bench "tasks/<package>.tar.gz" \
    --repo-type dataset --local-dir pkgs
mkdir -p /tmp/spb-task; tar -xzf pkgs/tasks/<package>.tar.gz -C /tmp/spb-task

harbor lint /tmp/spb-task      # static check; default rules must report nothing
harbor run --path /tmp/spb-task --agent <agent> --model <model>
```

`harbor run --path /tmp/spb-task --agent nop --print-config` resolves the task
without launching containers; `nop` submits nothing and is expected to score 0.
The `oracle` agent needs `solution/solve.sh`, which public tasks intentionally
do not ship. Harbor makes `.sh` verifier scripts executable itself, so the
extracted `tests/test.sh` needs no manual `chmod`.

## Fully offline verification: `spb export`

`spb export` downloads an active package plus its exact archived blobs and
plants them in the extracted task next to the pointer files:

```sh
python -m spb export --task <task-id> --out exported/<task-id>
# offline-friendly variant: reuse local caches instead of downloading
python -m spb export --task <task-id> --out exported/<task-id> \
    --package-cache dist/packages --artifact-cache dist/artifacts
```

It reads `catalog/release.json` and `catalog/tasks.jsonl`, extracts the package,
then writes every `kernel`, `disk` and `mount_*` blob to **both**
`environment/assets/<sha256>` and `tests/assets/<sha256>`; `vmlinux` stays
archive-only because it is not needed to boot. `fetch_assets.py` verifies size
and SHA-256 and skips the download when the embedded copy is already correct, so
the exported task no longer contacts the artifacts dataset at image build time.
The exported directory is what `harbor lint` and `harbor run` should receive.
Because the Dockerfiles still install QEMU and the cross-compiler from the
distro mirrors, a fresh image build on a completely isolated host additionally
needs a prebuilt base image or a local package mirror; the agent and verifier
containers themselves always run with `network_mode = "no-network"`.

## Failure and error classification

| Outcome | Where it comes from | Meaning |
| --- | --- | --- |
| `1.000000` (`target_crash_reproduced`) | all target tokens after the marker | task solved |
| `0.000000` | `missing_submission`, `compile_error` or `target_signature_missing` in `score.json` | agent-side failure |
| verifier error, no reward file | `poc_runner.py` exits 2 (missing/corrupt assets, QEMU cannot start, unreadable fixtures) | infrastructure failure, not a benchmark zero |
| agent timeout / environment failure | Harbor trial exception | not scored; retry or investigate |

`score.json` records `booted` and `marker_found`; a zero reward with
`marker_found = false` usually means the boot/serial capture failed, not a
wrong PoC.

## What is intentionally absent

* **No solution.** Public packages ship no `solution/`/`solve.sh`, so the
  `oracle` agent cannot be used; the syzbot C reproducer stays in the artifacts
  dataset under `oracle/` for audit and reference only.
* **No static or semantic grader** — reward comes only from the runtime
  signature check, not from prose, file formats or an LLM.
* **No vmlinux in the package**, and **no network** in either container.

## Validating the runtime path

`python -m unittest discover -s tests -v` runs offline with no Docker or
network. `tests/test_harbor.py` pins the package contract (schema, offline
separate verifier, fixtures, no oracle/vmlinux, deterministic bytes);
`tests/test_export.py` runs capture → release → export against the fake upstream
and checks the exact archived bytes land in both asset trees. At the data level,
`python -m spb audit --no-remote` checks catalog/release consistency and
`harbor lint` checks the rendered task directory.

## Native Harbor Hub publication

The release workflow publishes the active snapshot as a native Harbor Hub
dataset using the official Harbor 0.28 CLI. The Hub dataset is
`zeredy879/syz-pulse-bench`; each task is published as
`zeredy879/<task-id>`.

The publication layer is intentionally thin:

1. materialize the lightweight Hugging Face packages into
   `dist/harbor/<task-id>/`;
2. compute Harbor content digests and write a pinned `dataset.toml`;
3. publish the tasks and the dataset with `latest` plus the release id tag;
4. record `catalog/harbor-publication.json` and
   `catalog/snapshots/<release-id>.json`.

Kernel, disk, vmlinux, mount and oracle bytes are not uploaded to Harbor. They
remain in the Hugging Face artifacts dataset and are fetched at Docker build
time. The task package itself is only a few tens of KiB.

```text
Harbor Hub: zeredy879/syz-pulse-bench@latest       mutable, current active set
Harbor Hub: zeredy879/syz-pulse-bench@spb-<release> immutable snapshot tag
Hugging Face: zeredy879/syz-pulse-bench            packages + release manifest
Hugging Face: .../syz-pulse-bench-artifacts        kernel/disk/vmlinux/mount/text/oracle
GitHub: catalog/release.json + catalog/snapshots   membership + digests
```

The community leaderboard pins an immutable release id, not `latest`.

### Authentication

Publication requires a Harbor Hub API key. Create one in the Hub profile
settings, then add it as the GitHub Actions secret `HARBOR_API_KEY`.
`harbor` reads the key from the environment; it is never committed.

The Harbor namespace and dataset are configured in `config/capture.toml`:

```toml
[harbor]
namespace = "zeredy879"
dataset = "zeredy879/syz-pulse-bench"
public = true
```

Set them to the account or organization that owns the Hub package. The first
publication may require the account to have claimed the namespace.

### Publication state and retries

`catalog/harbor-publication.json` is the cross-platform publication record:

```json
{
  "status": "synced",
  "release_id": "...",
  "dataset": "zeredy879/syz-pulse-bench",
  "dataset_content_hash": "...",
  "revision": 3,
  "tags": ["latest", "..."],
  "published_at": "..."
}
```

`status` is `synced` only after the Harbor API confirms the dataset. The
release workflow also records `pending` state, snapshots and a recovery copy
before failing a configured publication. A failed run is retryable: task
packages are content-addressed, Harbor skips existing task versions, and the
next release updates the same snapshot. The GitHub and Hugging Face sides can
succeed while Harbor remains pending; the audit reports that state explicitly.

If the API key is absent, the workflow records a pending state with
`credentials-missing` and continues the Hugging Face release. It never reports
a native dataset as published.

### Runtime compatibility

Harbor registry compatibility and Harbor-hosted execution compatibility are
separate. Native publication does not imply that every hosted sandbox can run
QEMU.

- A task requires an x86_64 Linux host with Docker and enough disk for the
  task image plus its kernel/disk assets.
- The verifier uses QEMU TCG, not KVM. It does not require nested
  virtualization, but boot time is longer than native execution.
- The agent and verifier containers use `network_mode = "no-network"`. Image
  build is the only network step and fetches the pinned Hugging Face assets.
- Hosted Harbor execution has not been validated for this benchmark. Use a
  self-hosted Harbor environment unless a hosted sandbox is explicitly tested
  with both the image build and the QEMU boot.

Do not advertise cloud execution support that has not been tested.

### Snapshot hash semantics

A snapshot records two related values. `dataset_content_hash` is the local
Harbor manifest hash computed from the pinned task digests. Once the API
confirms publication, the snapshot's `harbor.content_hash` and `harbor.revision`
record the server-side dataset version; the publication state and audit compare
against those values. The task membership and all artifact digests remain
unchanged across that metadata completion.

Verified on 2026-12-10 against the published snapshot: the native dataset was
downloaded with `harbor download zeredy879/syz-pulse-bench@spb-6b88c902acf25101`
(five tasks), one task resolved with `harbor run --print-config`, and a local
Docker run with the `nop` agent completed with zero exceptions and the expected
zero reward. Hosted Harbor execution remains unverified.
