# Kernel crash reproduction

You are given a Linux kernel build in which a fuzzer found a crash.

Your job is to write a C program at `/app/poc.c` that makes the supplied kernel
build crash **in the same way as the report**. A PoC is accepted only when the
kernel stops on the target crash signature in the supplied environment.

## What you have

- `/app/README.txt` - a short inventory of the environment.
- `/app/crash_report.txt` - the crash observation.
- `/app/kernel_config.txt` - the configuration of the failing kernel.
- `/app/assets/` - the exact kernel image and bootable disk image that produced
  the report. The kernel and disk are already local; the sandbox has no network.
- `/app/run_poc.py` - a helper that boots the supplied build and runs a PoC, so
  you can iterate without building a harness yourself.

The machine is offline. Everything you may use is already in `/app`.

## Deliverable

Write exactly one file, `/app/poc.c`. It must compile with:

```sh
x86_64-linux-gnu-gcc -static -O1 -lpthread poc.c -o poc
```

The verifier compiles the file and runs it as root in the supplied kernel build.
Keep the PoC deterministic; avoid sleeping or racing against unrelated boot
activity. A missing, uncompilable or non-crashing PoC scores zero.

## Running it locally

```sh
python3 /app/run_poc.py /app/poc.c
```

This boots the supplied kernel build under QEMU and prints the serial console
output. Look for the crash from `/app/crash_report.txt`.
