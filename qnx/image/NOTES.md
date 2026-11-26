# QNX 8.0 IFS notes

The IFS (`qnx800.ifs`) and the cross-compiled binaries next to it are build artifacts. They contain QNX proprietary binaries and are never committed (see `.gitignore`).

Exit QEMU (`-nographic`): Ctrl-A, then X.

Host environment: source the `qnxsdp-env.sh` of your own QNX SDP 8.0 installation. Examples assume it sits beside this repository:

```bash
source ../../../qnxsdp-8.0.6/qnxsdp-env.sh
```

From this directory (after `make -C ../driver`):

```bash
mkifs -v qnx800_pci.build qnx800.ifs
../../../qemu-8.2.2/build/qemu-system-x86_64 -machine q35 -m 1G -smp 2 \
  -enable-kvm -cpu host -nographic \
  -device vnpu-pci,id=vnpu0,addr=04.0 \
  -device vnpu-tiny-mlp,id=vnpu1,addr=05.0 \
  -kernel qnx800.ifs
```

Use `-enable-kvm -cpu host` only when `/dev/kvm` exists and is readable and writable. Otherwise drop those two flags and use `-cpu max`. `-machine q35` is required so `pci-server` has MCFG.

Automated run from the repository root: `python3 tests/qnx/test_l3.py`.

`qnx800_pci.build` takes every QNX file from `${QNX_TARGET}` and the `vnpu-*` binaries from this directory. `toybox` comes from `$QNX_TARGET/x86_64/usr/bin/toybox`.
