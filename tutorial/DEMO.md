# Experiment 1: the demo in the video

Follow this file from top to bottom. It is the whole first experiment: clone, host check, QEMU with both devices, then the QNX 8.0 guest log. You do not need [`CODELAB.md`](CODELAB.md) to finish.

The other experiment is [`CODELAB.md`](CODELAB.md). It starts again from clone and then changes one recipe number. Do not switch to it in the middle of this page.

Keep QEMU and the QNX SDP beside the clone:

```text
<workspace>/
  qnx-vnpu-gen/
  qemu-8.2.2/
  qnxsdp-8.0.6/
```

Set `QEMU` and `QNX_SDP` if you use other paths. Neither tree belongs in this repository.

## What you need

Host check:

- `git`
- Python 3.10 or newer
- `gcc` (one host-side test compiles `libvnpu`; no extra Python package)

QEMU step:

- QEMU 8.2.2 source
- `ninja`, and the libraries that QEMU's `configure` step reports as missing

QNX step:

- a licensed QNX SDP 8.0, installed for your user
- the SDP provides the cross compiler and `mkifs`

## 1. Clone and run the host check

```bash
git clone https://github.com/xiaotongyuan/devpost_qnx_2026 qnx-vnpu-gen
cd qnx-vnpu-gen
python3 --version
gcc --version
scripts/run_demo.sh
```

A finished run ends with `Layers run: L1`. That checks both chip inputs, confirms the committed generated files match them, and runs the generator tests. QEMU and QNX are not involved.

## 2. Build QEMU with both devices

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
mkdir -p ../qemu-8.2.2/build
(cd ../qemu-8.2.2/build && ../configure --target-list=x86_64-softmmu)
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

`configure` is only for a new build directory. Confirm both device names:

```bash
../qemu-8.2.2/build/qemu-system-x86_64 -device help 2>&1 | grep vnpu
```

```text
vnpu-pci
vnpu-tiny-mlp
```

`vnpu-pci` is the QEMU name of `h20_lite`. `vnpu-tiny-mlp` is `tiny_mlp`. If either name is missing, rerun `install-qemu` and rebuild before step 3.

## 3. Boot QNX and print the guest log

```bash
export QNX_SDP=../qnxsdp-8.0.6
export QEMU=../qemu-8.2.2/build/qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
```

The command builds the QNX image, boots it in QEMU, and prints the guest's serial log as two sections. There is no QNX desktop. `vnpu-h20` is the on-screen name of `h20_lite`; the QEMU device and the raw driver log still say `vnpu-pci`.

This is a finished run. The contract values are 64 hex digits; they will not match the placeholder below.

```text
=== Welcome to QNX 8.0 Virtual NPU Testbed ===

===== vnpu-h20 =====
vid/did: 1234/8020
vnpu-h20: PROBE PASS
vnpu-h20: /dev/vnpu0 ready contract=<64 hex>
vnpu-h20: task NOP
vnpu-h20: task INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10
vnpu-h20: task RELU [ff,00,02,fd] -> [00,00,02,00]
vnpu-h20: task MATMUL_4X4 identity * [1..16] = [1..16]
vnpu-h20: MSI vector=256 attached desc_len=32
vnpu-h20: SHUTDOWN PASS
vnpu-h20: TEST PASSED

===== vnpu-tiny-mlp =====
vid/did: 1234/8030
vnpu-tiny-mlp: PROBE PASS
vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=<64 hex>
vnpu-tiny-mlp: task NOP
vnpu-tiny-mlp: task INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10
vnpu-tiny-mlp: task RELU [ff,00,02,fd] -> [00,00,02,00]
vnpu-tiny-mlp: task MATMUL_4X4 identity * [1..16] = [1..16]
vnpu-tiny-mlp: completion poll
vnpu-tiny-mlp: SHUTDOWN PASS
vnpu-tiny-mlp: TEST PASSED
```

`h20_lite` is device `1234/8020`. It submits a 32-byte BAR2 descriptor and finishes with one MSI. `tiny_mlp` is device `1234/8030`. MSI is off, so it finishes by polling a status register. The same client runs NOP, INT8 dot product, RELU, and a 4x4 matmul on both. The unittest list ends with `Ran 12 tests` and `OK`.

`SHUTDOWN PASS` means the Resource Manager exited. The PCIe device is still in the guest.

This experiment is done when both sections print `TEST PASSED`.

## When a step fails

- `Python 3.10 or newer is required` or `gcc not found`: install those two on the host and rerun step 1.
- `QEMU not found` or `grep vnpu` prints nothing, or only one name: rerun `install-qemu`, rebuild QEMU, and set `QEMU` to that `qemu-system-x86_64`.
- `QNX SDP not found`, or the guest test is skipped: set `QNX_SDP` to the licensed SDP root. A skipped run is not a pass.
- QNX tools complain about a license lock: run from your normal user, with a writable `~/.qnx`.
- `[STALE] generated outputs differ`: `python3 tools/gen_vchip.py generate --spec chips/<chip>/spec.json` for the chip named in the message, then `--check` again. Do not edit files under `generated/` by hand.
