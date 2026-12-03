# L3: QNX guest

Boots a QNX 8.0 IFS. Proves that `pci-tool` sees both `1234:8020` and `1234:8030`, that both common-core resource managers attach (`/dev/vnpu0`, `/dev/vnpu_mlp0`), and that `DCMD_VNPU_SUBMIT_OP` runs the T-OP-02 vector on both chips. The `h20_lite` manager writes the fixed 32-byte descriptor into the reserved BAR2 window, waits for one MSI vector delivered as a `SIGEV_PULSE`, and replies to the submit devctl asynchronously; the log shows `vnpu-pci: MSI vector=256 attached`, `H20 DESCRIPTOR MSI PASS`, and `H20 RESERVED REJECT PASS` (client SRAM access may not touch the descriptor window). The `tiny_mlp` manager polls (`vnpu-tiny-mlp: completion poll`, `TINY POLL PASS`). An unknown logical operation makes the Resource Manager return `ENOTSUP` before MMIO. Before the generic clients run, `vnpu-recovery-test` clears `IRQ_EN` through raw MMIO so a submit never raises its MSI, and cancels it three ways (the 1 s timeout, a signal, and a killed client). After each cancel the resource manager must reset and re-init the device before the next device access (`vnpu-pci: RECOVERY PASS reason=...`), and the next ordinary submit must succeed (`H20 TIMEOUT RECOVERY PASS`, `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`, `H20 RECOVERY ALL PASS`). The same `vnpu-client` binary, linked with `libvnpu.a`, then runs all four logical operations on both nodes and reports `caps=0xf`, `status=0x1` (`VNPU_STATUS_DONE`), and two distinct combined backend IDs. After the clients run, both resource managers are stopped with `SIGTERM`, and the log must contain one `PROBE PASS` and one `SHUTDOWN PASS` for each device. The IDs printed by the guest must also match `chips/*/generated/manifest.json`.

Requirements:

- a QNX SDP 8.0 installation that you are licensed to use (not part of this repository). By default the test looks for `../qnxsdp-8.0.6` beside the repository; set `QNX_SDP` to use another path. The test exports `QNX_HOST` / `QNX_TARGET` itself.
- a QEMU binary that contains both `vnpu-pci` and `vnpu-tiny-mlp`, each built from its generated shell plus its handwritten model via `install-qemu` (default `../qemu-8.2.2/build/qemu-system-x86_64`, override with `QEMU=`).

```bash
cd qnx-vnpu-gen
python3 tests/qnx/test_l3.py                  # unittest output only (13 tests)
python3 tests/qnx/test_l3.py --print-markers  # plus the key guest lines
python3 tests/qnx/test_l3.py --print-log      # plus the full guest serial log
```

`VNPU_L3_PRINT_MARKERS=1` and `VNPU_L3_PRINT_LOG=1` do the same through the environment. In marker mode the `make` / `mkifs` output is hidden unless a build step fails. The marker view prints two sections, `vnpu-h20` then `vnpu-tiny-mlp`, each in the order probe, task, MSI or poll, shutdown, TEST PASSED. `vnpu-h20` is that view's label; the driver log and the QEMU device name remain `vnpu-pci`. `--print-log` is the raw interleaved serial log.

Manual run (after `source <sdp>/qnxsdp-env.sh`):

```bash
make -C qnx/driver
cd qnx/image && mkifs -v qnx800_pci.build qnx800.ifs && cd ../..

../qemu-8.2.2/build/qemu-system-x86_64 -machine q35 -m 1G -smp 2 \
  -enable-kvm -cpu host -nographic \
  -device vnpu-pci,id=vnpu0,addr=04.0 \
  -device vnpu-tiny-mlp,id=vnpu1,addr=05.0 \
  -kernel qnx/image/qnx800.ifs
```

`qnx800.ifs` and the driver/test binaries are build artifacts; do not commit them.
