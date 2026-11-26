# Quickstart: run a generated vNPU with QNX

This guide takes the two shipped chip contracts through generation, QEMU installation, and an optional QNX boot. It is for running the existing demo, not for testing the generator itself.

To define or modify a chip, use [`AUTHORING.md`](AUTHORING.md). For test ownership and failure diagnosis, use [`../tests/PLAN.md`](../tests/PLAN.md).

## What you will run

```mermaid
flowchart LR
    Inputs["spec.json + recipe.json"] --> Gen["generate"]
    Gen --> Shell["QEMU device shell<br/>+ hw_defs header"]
    Model["handwritten model"] --> Qemu["QEMU PCIe vNPU"]
    Shell --> Qemu
    Gen --> Backend["QNX backend"]
    App["vnpu-client"] --> Lib["libvnpu"]
    Lib --> ResMgr["Resource Manager"]
    Backend --> ResMgr
    ResMgr -->|"MMIO"| Qemu
```

The same handwritten Resource Manager core, library, and client are used for both `h20_lite` and `tiny_mlp`; only their QEMU devices (generated shell plus handwritten behavioral model) and generated backend tables differ.

## Prerequisites

The first stage needs:

- Python 3.10 or newer;
- `gcc`;
- `git`.

The optional QEMU stage needs a QEMU 8.2.2 source tree and build dependencies. The optional QNX stage needs your own licensed QNX SDP 8.0 installation.

Keep external software beside this repository by default:

```text
<workspace>/
  qnx-vnpu-gen/
  qemu-8.2.2/
  qnxsdp-8.0.6/
```

Use `QEMU=<path-to-qemu-system-x86_64>` and `QNX_SDP=<path-to-sdp>` if your layout differs.

This repository contains no QNX SDP files, licenses, IFS images, or cross-compiled binaries. Keep locally built QNX images private and uncommitted. QEMU is also a separate project with its own license.

## 1. Clone and run the host demo

```bash
git clone https://github.com/xiaotongyuan/devpost_qnx_2026 qnx-vnpu-gen
cd qnx-vnpu-gen

python3 --version
gcc --version
scripts/run_demo.sh
```

The script validates both chips, checks their committed generated artifacts, and runs the host-side checks. A successful run ends with:

```text
Layers run: L1
```

`L1` is the CI name of the host generator suite (72 tests: 7 header tests plus 65 schema and generator tests). You do not need to understand the test layering to continue.

## 2. Generate the two devices

Generated files are committed, so a fresh clone should already be current. Run generation explicitly to see the primary user workflow:

```bash
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
```

`generate` first validates each spec, the adjacent `recipe.json`, and all cross-references. It then emits:

- one QEMU device shell, `qemu/device/generated/vnpu_<chip>.c`, and one hardware header, `qemu/device/generated/vnpu_<chip>_hw_defs.h`, per chip;
- QNX backend source under `qnx/driver/generated/`;
- the manifest with contract IDs, `chips/<name>/generated/manifest.json`.

Generation never touches the handwritten behavioral models in `qemu/device/models/<chip>/vnpu_<chip>_model.c`.

Verify that regeneration was deterministic:

```bash
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json --check
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

Both checks should report that generated outputs are current, and `git status` should be empty.

## 3. Inspect the contract boundary

The hardware-owned input is:

```bash
cat chips/tiny_mlp/spec.json
```

It defines PCI/BAR facts, resource metadata, registers, bitfields, and hardware operations.

The software-owned input is:

```bash
cat chips/tiny_mlp/recipe.json
```

It defines the `/dev` node, lifecycle sequences, and logical operation steps using symbolic register and bit names. It contains no numeric register offsets or opcodes.

The generator resolves both into:

```bash
grep -n 'tiny_mlp_int8_dot_steps' qnx/driver/generated/tiny_mlp_backend.c
cat chips/tiny_mlp/generated/manifest.json
```

The manifest's hardware, recipe, and combined IDs identify the exact contract used by the generated backend.

## 4. Build QEMU with the generated shells and models

Skip this section if you only want the host workflow.

Install the generated shells and the handwritten models into a QEMU 8.2.2 tree:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
mkdir -p ../qemu-8.2.2/build
(cd ../qemu-8.2.2/build && ../configure --target-list=x86_64-softmmu)
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

The configure step is only needed for a new build directory. `install-qemu` is idempotent: it regenerates the shells, copies them together with every model C file under `qemu/device/models/`, and may be rerun at any time. After you edit a model you do not need to regenerate; rerun `install-qemu`, rebuild QEMU, then rerun `scripts/run_demo.sh --l2` (and L3 if you have a QNX SDP).

Confirm that QEMU contains both devices:

```bash
../qemu-8.2.2/build/qemu-system-x86_64 -device help 2>&1 | grep vnpu
```

Expected names:

```text
vnpu-pci
vnpu-tiny-mlp
```

Run the virtual hardware (generated shells plus handwritten models) without a guest OS:

```bash
scripts/run_demo.sh --l2
```

This qtest-based check (54 tests: 45 for `h20_lite`, 9 for `tiny_mlp`) exercises PCI discovery, register behavior, BAR2 SRAM, descriptor validation, asynchronous execution, MSI delivery, and the modeled operations. Detailed commands and expectations are in [`../tests/PLAN.md`](../tests/PLAN.md).

## 5. Boot the QNX demo

Skip this section if you do not have a licensed QNX SDP 8.0 installation.

The automated route builds both Resource Managers and clients, creates an IFS, boots QNX with both vNPU PCI devices, and checks the serial log:

```bash
QNX_SDP=../qnxsdp-8.0.6 \
QEMU=../qemu-8.2.2/build/qemu-system-x86_64 \
python3 tests/qnx/test_l3.py --print-markers
```

The important output is:

```text
vnpu-pci: PROBE PASS
vnpu-pci: MSI vector=256 attached
vnpu-pci: /dev/vnpu0 ready contract=<64 hex>
vnpu-tiny-mlp: PROBE PASS
vnpu-tiny-mlp: completion poll
vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=<64 hex>
H20 DESCRIPTOR MSI PASS desc_off=0x3fff000 desc_len=32 irq_status=0x0
TEST PASSED
TINY POLL PASS
MLP TEST PASSED
vnpu-pci: RECOVERY PASS reason=timeout
H20 TIMEOUT RECOVERY PASS waited_ms=<n>
vnpu-pci: RECOVERY PASS reason=unblock
H20 UNBLOCK RECOVERY PASS interrupted_ms=<n>
vnpu-pci: RECOVERY PASS reason=close
H20 CLIENT-DEATH RECOVERY PASS
H20 RECOVERY ALL PASS
VNPU CLIENT PASS node=/dev/vnpu0 ops=NOP,INT8_DOT,RELU,MATMUL_4X4 caps=0xf contract=<64 hex> status=0x1
VNPU CLIENT PASS node=/dev/vnpu_mlp0 ops=NOP,INT8_DOT,RELU,MATMUL_4X4 caps=0xf contract=<64 hex> status=0x1
vnpu-pci: SHUTDOWN PASS
vnpu-tiny-mlp: SHUTDOWN PASS
```

These lines demonstrate that:

- QNX discovered both PCI devices;
- each generated backend completed its lifecycle recipe;
- `h20_lite` submitted through the BAR2 descriptor and completed with one MSI vector, while `tiny_mlp` completed by polling;
- a cancelled in-flight `h20_lite` job (timeout, signal, or a killed client) makes the Resource Manager reset and re-init the device before the next command — each cancel prints `vnpu-pci: RECOVERY PASS reason=...` (`close` or `unblock` for a killed client) and the next ordinary submit succeeds;
- the same `vnpu-client` binary used the same `libvnpu` API and ran all four logical operations on both device nodes (`caps=0xf` on each);
- each runtime contract ID matches its generated manifest.

To build and boot manually:

```bash
source ../qnxsdp-8.0.6/qnxsdp-env.sh
make -C qnx/driver
(cd qnx/image && mkifs -v qnx800_pci.build qnx800.ifs)

../qemu-8.2.2/build/qemu-system-x86_64 \
  -machine q35 -m 1G -smp 2 -nographic -cpu max \
  -device vnpu-pci,id=vnpu0,addr=04.0 \
  -device vnpu-tiny-mlp,id=vnpu1,addr=05.0 \
  -kernel qnx/image/qnx800.ifs
```

Use `-enable-kvm -cpu host` instead of `-cpu max` only when `/dev/kvm` is readable and writable. Exit QEMU with Ctrl-A, then X. More QNX image details are in [`../tests/qnx/README.md`](../tests/qnx/README.md).

## 6. Where to go next

- Define a third chip or change an operation: [`AUTHORING.md`](AUTHORING.md).
- Understand which suite owns a failure: [`../tests/PLAN.md`](../tests/PLAN.md).
- Review the complete hardware feature map: [`../tools/feature_and_test.md`](../tools/feature_and_test.md).
- Read the Resource Manager recipe interpreter: `qnx/driver/core/vnpu_engine.c`.

## Troubleshooting

- `[STALE] generated outputs differ`: run `generate` without `--check` for the affected chip.
- A validation error names a JSON field: correct that field in `spec.json` or `recipe.json`; generation writes nothing on invalid input.
- QEMU does not list the devices: rerun `install-qemu`, then rebuild QEMU. A model C file must be installed too, or the device will have no compute behavior.
- `QEMU not found`: set `QEMU` to the built `qemu-system-x86_64`.
- QNX is skipped: set `QNX_SDP` to a valid licensed SDP installation.
- QNX tools report a license or configuration error: run them as your normal user with a valid license and writable `~/.qnx`.
- The QNX guest sees only one PCI device: reinstall both devices (generated shells and models) into QEMU and rebuild.
- A manual QNX build says to source the environment: source `<sdp>/qnxsdp-env.sh` first.
