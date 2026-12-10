This environment contains one exact syzbot kernel build.

crash_report.txt    the crash observation that must be reproduced
kernel_config.txt   the configuration of the failing kernel
assets/             the kernel image and bootable disk image used by syzbot
run_poc.py          helper: boot assets/ and run a PoC locally
poc.c               your deliverable (create this file)

The sandbox has no network access. The build is x86_64 and is started with QEMU.
