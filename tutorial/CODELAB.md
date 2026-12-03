# QNX 8.0 Codelab: Build, Drive, and Evolve a Virtual PCIe NPU

Follow this codelab from top to bottom. It is a complete, standalone walkthrough — you do not need [`DEMO.md`](DEMO.md) first (that file is the shorter path for reproducing the demo video). If you already ran `DEMO.md`, start here anyway: every install and generation command is idempotent.

You are done when Section 4 restores a clean `git status` and Section 7 prints `TEST PASSED` for both chips on QNX 8.0.

To define your own chip, use [`AUTHORING.md`](AUTHORING.md). For test ownership and failure diagnosis, use [`../tests/PLAN.md`](../tests/PLAN.md).

## What you will learn

- How a QNX 8.0 user-space Resource Manager discovers a PCIe device through `pci-server`, maps BAR0/BAR2 with `mmap_device_memory`, registers `/dev/vnpu0` and `/dev/vnpu_mlp0`, serves `devctl` calls from `libvnpu`, and handles MSI completion via `InterruptAttachEvent` + `SIGEV_PULSE` with an asynchronous `devctl` reply and cancel recovery.
- How a contract-driven generator splits hardware facts (`spec.json`) from software programming policy (`recipe.json`) to emit a QEMU PCIe device shell/header and a QNX backend table that feeds one common Resource Manager core.
- How to build QEMU 8.2.2 with two different virtual NPUs (`h20_lite` using a 32-byte BAR2 descriptor + one-vector MSI, and `tiny_mlp` using MMIO operand registers + polled completion) and verify them without a guest OS.
- How changing a software recipe parameter updates only the recipe and combined contract IDs while leaving the hardware contract untouched.
- How changing a hardware contract value (`OP_INT8_DOT_PRODUCT` in `chips/tiny_mlp/spec.json`) regenerates the device header and QNX backend so the exact same unchanged `vnpu-client` binary still passes on QNX 8.0.

## Time

| Section | Activity | Typical time |
| --- | --- | --- |
| 1–3 | Clone, run host L1 checks, regenerate, inspect `spec.json` vs `recipe.json` | 3–5 min |
| 4 (Part A) | Edit a recipe poll bound, check contract IDs, restore | 2–3 min |
| 4 (Part B) | Edit a hardware opcode, regenerate, confirm L1 still passes (plus optional QEMU + QNX re-run) | 5–10 min |
| 5 | Download, configure, and build QEMU 8.2.2 + run L2 qtest (**longest step**) | 10–25 min first build (15–60 s incremental) |
| 6 | Read how QNX 8.0 sees and drives the PCIe device | 3–5 min |
| 7 | Build QNX 8.0 IFS, boot guest, verify both chips (or compare recorded logs) | 2–5 min |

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
    ResMgr -->|"MMIO / MSI"| Qemu
```

The same handwritten Resource Manager core, `libvnpu` library, and `vnpu-client` binary run unchanged on both `h20_lite` and `tiny_mlp`; only their QEMU devices (generated shell plus handwritten behavioral model) and generated backend tables differ.

## Prerequisites

- **Host OS**: Linux `x86_64` (tested on Ubuntu under WSL2; native Windows and macOS are untested).
- **Sections 1–4 (host only)**: Python 3.10 or newer, `gcc`, and `git`. No extra Python packages are needed.
- **Section 5 (QEMU + L2)**: QEMU 8.2.2 source ([`https://download.qemu.org/qemu-8.2.2.tar.xz`](https://download.qemu.org/qemu-8.2.2.tar.xz)), `ninja`, and the build libraries QEMU's `configure` reports (on Debian/Ubuntu: `build-essential curl ninja-build tar xz-utils libglib2.0-dev libpixman-1-dev pkg-config python3 python3-venv`). [`scripts/setup_qemu.sh`](../scripts/setup_qemu.sh) automates the download and build.
- **Section 7 (QNX 8.0 guest + L3)**: a licensed QNX SDP 8.0 installed for your user, providing the `qcc` cross compiler and `mkifs`. QNX SDP 8.0 is free for non-commercial use through **QNX Everywhere**: [https://qnx.software/en/developers/get-started/qnx-everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere).

If you do not have QEMU yet, you can still complete Sections 1–4 (host checks and both contract exercises). If you have QEMU but no QNX SDP, stop after Section 6 and compare with the recorded QNX guest logs linked in Section 7.

Keep external software beside this repository by default:

```text
<workspace>/
  qnx-vnpu-gen/
  qemu-8.2.2/
  qnxsdp-8.0.6/
```

Use `QEMU=<path-to-qemu-system-x86_64>` and `QNX_SDP=<path-to-sdp>` if your layout differs.

This repository contains no QNX SDP files, licenses, IFS images, or cross-compiled binaries. Keep locally built QNX images private and uncommitted. QEMU is a separate project under its own license.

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

`L1` is the CI name of the host generator suite (72 tests: 7 header tests in `tests/generator/test_headers.py` plus 65 schema and generator tests in `tests/generator/test_schema.py`).

## 2. Generate the two devices

Generated files are committed, so a fresh clone should already be current. Run generation explicitly to see the primary workflow:

```bash
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
```

`generate` first validates each spec, the adjacent `recipe.json`, and all cross-references. It then emits:

- one QEMU device shell, `qemu/device/generated/vnpu_<chip>.c`, and one hardware header, `qemu/device/generated/vnpu_<chip>_hw_defs.h`, per chip;
- QNX backend source under `qnx/driver/generated/` (plus `qnx/driver/vnpu_devctl.h`);
- the manifest with contract IDs, `chips/<name>/generated/manifest.json`.

Generation never touches the handwritten behavioral models in `qemu/device/models/<chip>/vnpu_<chip>_model.c`.

Verify that regeneration was deterministic:

```bash
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json --check
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

Both checks should report that generated outputs are current, and `git status --short` should be empty.

## 3. Inspect the contract boundary

The hardware-owned input is:

```bash
cat chips/tiny_mlp/spec.json
```

It defines PCI/BAR facts, resource metadata, registers, bitfields, and hardware operations (such as `OP_INT8_DOT_PRODUCT` with opcode `0x10`).

The software-owned input is:

```bash
cat chips/tiny_mlp/recipe.json
```

It defines the `/dev` node, lifecycle sequences (`probe`, `reset`, `init`, `shutdown`), and logical operation steps using symbolic register and bit names. It contains no numeric register offsets or opcodes.

The generator resolves both into:

```bash
grep -n 'tiny_mlp_int8_dot_steps' qnx/driver/generated/tiny_mlp_backend.c
cat chips/tiny_mlp/generated/manifest.json
```

The manifest records three SHA-256 contract IDs (`hardware_contract_id`, `recipe_profile_id`, and `combined_backend_id`) that tie the runtime driver back to the exact inputs that produced it.

## 4. Hands-on exercises: evolve a recipe, then evolve the hardware contract

This section has two short exercises on `tiny_mlp`. Part A changes only software policy; Part B changes the hardware register contract and proves that the QNX application does not need to change.

### Part A: Change one recipe number (poll bound), then restore it

In `chips/tiny_mlp/recipe.json`, the `doorbell` template polls `REG_STATE` with `"max_iterations": 10000`. Change `10000` to `20000`, then check drift:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
```

This prints `[STALE] generated outputs differ`. Regenerate and inspect the manifest diff:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
git diff -- chips/tiny_mlp/generated/manifest.json
```

Notice the isolation:

- `recipe_profile_id` and `combined_backend_id` change;
- `hardware_contract_id` stays the same;
- `qemu/device/generated/vnpu_tiny_mlp.c` and `qemu/device/generated/vnpu_tiny_mlp_hw_defs.h` stay unchanged, because no hardware fact changed.

Change `20000` back to `10000` in `chips/tiny_mlp/recipe.json`, then regenerate and verify a clean tree:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

`--check` prints `[OK] generated outputs are current for chips/tiny_mlp/spec.json`, and `git status --short` is empty.

### Part B: Change the hardware contract and watch the application not change

Now change a real hardware fact: the opcode of `OP_INT8_DOT_PRODUCT` in `chips/tiny_mlp/spec.json`.

First confirm that neither the handwritten QEMU model nor the QNX client hardcodes `0x10`:

```bash
grep -n 'VNPU_TINY_MLP_OP_INT8_DOT_PRODUCT' qemu/device/models/tiny_mlp/vnpu_tiny_mlp_model.c
grep -n 'VNPU_API_OP_INT8_DOT' tests/qnx/vnpu_client.c
```

- `qemu/device/models/tiny_mlp/vnpu_tiny_mlp_model.c` checks `op == VNPU_TINY_MLP_OP_INT8_DOT_PRODUCT` from the generated header.
- `chips/tiny_mlp/recipe.json` binds `"logical_op": "INT8_DOT"` to `"hw_op": "OP_INT8_DOT_PRODUCT"` by name.
- `tests/qnx/vnpu_client.c` submits the chip-independent logical op `VNPU_API_OP_INT8_DOT` through `libvnpu`.

Edit `chips/tiny_mlp/spec.json` and change `"OP_INT8_DOT_PRODUCT"`'s `"code"` from `"0x10"` to `"0x12"`. Then regenerate and inspect what changed:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
git diff --stat
git diff -- chips/tiny_mlp/generated/manifest.json qemu/device/generated/ qnx/driver/generated/
```

Only three generated files change:

1. `qemu/device/generated/vnpu_tiny_mlp_hw_defs.h`: `#define VNPU_TINY_MLP_OP_INT8_DOT_PRODUCT 0x10` becomes `0x12`.
2. `qnx/driver/generated/tiny_mlp_backend.c`: the `VNPU_STEP_WRITE_HW_OP` step in `tiny_mlp_int8_dot_steps` and the `tiny_mlp_ops` table update from `0x10u` to `0x12u`, and `.backend_id` updates.
3. `chips/tiny_mlp/generated/manifest.json`: `hardware_contract_id` and `combined_backend_id` change, while **`recipe_profile_id` stays unchanged** (the software recipe did not change).

`qemu/device/generated/vnpu_tiny_mlp.c` does not change (the generated shell contains no kernel opcodes), and neither `vnpu_tiny_mlp_model.c`, `qnx/driver/core/*`, `qnx/lib/*`, nor `tests/qnx/vnpu_client.c` needs a single edit.

L1 must stay green: opcode numbers and `tiny_mlp` hardware contract IDs are read from the live spec, not pinned to `0x10`. Run:

```bash
python3 tests/generator/test_headers.py
python3 tests/generator/test_schema.py
```

Both suites pass (7 + 65). L2 qtest (`tests/vchip/test_tiny_mlp.py` and `tests/vchip/test_vnpu.py`) is also unchanged once QEMU is rebuilt, because `test_tiny_mlp.py` exercises `NOP` (`0x00`), `RELU` (`0x20`), `MATMUL_4X4` (`0x30`), and unknown opcode `0xFF`.

**Prove the unchanged QNX application still passes** (if this is your first pass and you have not built QEMU yet, finish Section 5 and Section 7 first, then come back to run this step; otherwise run it now):

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64

export QNX_SDP=../qnxsdp-8.0.6
export QEMU=../qemu-8.2.2/build/qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
```

`install-qemu` updates `vnpu_tiny_mlp_hw_defs.h` in QEMU so `ninja` recompiles `vnpu_tiny_mlp_model.c` with `0x12`, and `test_l3.py` rebuilds `vnpu-mlp-resmgr` with the regenerated `tiny_mlp_backend.c`. Look at `qnx/driver/Makefile`: `vnpu-client` does not depend on any generated backend or hardware header and is not even recompiled, yet it still prints `vnpu-tiny-mlp: task INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10` and `TEST PASSED` for both chips (`VNPU CLIENT PASS` for `/dev/vnpu0` and `/dev/vnpu_mlp0` in `--print-log`), with the new `tiny_mlp` `contract=<64 hex>` matching `chips/tiny_mlp/generated/manifest.json`.

**Restore the shipped hardware contract**: change `"0x12"` back to `"0x10"` in `chips/tiny_mlp/spec.json`, regenerate, and verify a clean tree:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

If you rebuilt QEMU during Part B, reinstall and rebuild QEMU so it matches the restored `0x10` contract:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

Leave `git status --short` empty before continuing.

## 5. Build QEMU with the generated shells and models

Section 7 boots this QEMU binary. Stop here only if you do not plan to build QEMU 8.2.2.

### Quick path (recommended)

[`scripts/setup_qemu.sh`](../scripts/setup_qemu.sh) downloads QEMU 8.2.2 from `https://download.qemu.org/qemu-8.2.2.tar.xz` into `../qemu-8.2.2` (if not already present), runs `install-qemu`, configures `--target-list=x86_64-softmmu`, builds `qemu-system-x86_64` with `ninja`, and verifies both vNPU devices:

```bash
scripts/setup_qemu.sh
```

Pass `--qemu-dir <path>` to use a different directory.

### Manual commands

If you already unpacked QEMU 8.2.2 at `../qemu-8.2.2` (or prefer running each step yourself):

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
mkdir -p ../qemu-8.2.2/build
(cd ../qemu-8.2.2/build && ../configure --target-list=x86_64-softmmu)
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

The `configure` step is only needed for a new build directory. `install-qemu` is idempotent: it regenerates the shells, copies them together with every model C file under `qemu/device/models/`, and may be rerun at any time. After you edit a handwritten model you do not need to regenerate; rerun `install-qemu`, rebuild QEMU, then rerun `scripts/run_demo.sh --l2` (and L3 if you have a QNX SDP).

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

## 6. How QNX sees the device

Before booting the guest, here is what happens inside QNX 8.0 when both virtual PCIe NPUs come up:

1. **PCI enumeration**: the IFS startup script (`qnx/image/qnx800_pci.build`) launches `pci-server` using `qnx/image/pci_server.cfg` (x86 PCI hardware and bus-config modules). `pci-tool` then sees both emulated endpoints on the PCIe bus: `1234:8020` (`h20_lite`) and `1234:8030` (`tiny_mlp`).
2. **Attach and BAR mapping**: each user-space Resource Manager instance (`vnpu-resmgr` and `vnpu-mlp-resmgr`) is compiled from the same core (`qnx/driver/core/vnpu_resmgr.c`) linked with a different generated backend (`qnx/driver/generated/*_backend.c`). In `map_bars()`, it calls `pci_device_find` and `pci_device_attach`, reads BAR0/BAR2 addresses with `pci_device_read_ba`, enables memory space (and PCI Bus Master for MSI), and maps both BARs uncached into user space with `mmap_device_memory`.
3. **Bring-up and `/dev` registration**: `bring_up()` runs the backend's `probe`, `reset`, and `init` recipes through `vnpu_engine_execute` (`qnx/driver/core/vnpu_engine.c`). The Resource Manager then registers `/dev/vnpu0` or `/dev/vnpu_mlp0` via `resmgr_attach`, wiring `io_devctl`, `io_close_ocb`, and `io_unblock`.
4. **Application `devctl` calls**: `vnpu-client` calls `libvnpu` (`qnx/lib/libvnpu.c`), which translates portable operations into QNX `devctl` commands (`DCMD_VNPU_QUERY_CAPS`, `DCMD_VNPU_SRAM_WR`, `DCMD_VNPU_SRAM_RD`, `DCMD_VNPU_SUBMIT_OP` from `qnx/driver/vnpu_dcmd.h`).
5. **MSI vs. polling and cancel recovery**:
   - On `h20_lite`, `arm_msi()` enables `CAPID_MSI` (`pci_device_cfg_cap_enable`), attaches a `SIGEV_PULSE` event (`SIGEV_PULSE_INT_INIT`) via `InterruptAttachEvent`, and creates a `TimerCreate` watchdog. On `DCMD_VNPU_SUBMIT_OP`, `vnpu_engine_job_run` writes the 32-byte BAR2 descriptor, rings `CTRL_START`, and suspends at `VNPU_STEP_WAIT_IRQ` so `io_devctl` returns `_RESMGR_NOREPLY`. When the MSI arrives, `irq_pulse` acknowledges `REG_IRQ_STATUS` (RW1C), finishes the recipe, and replies asynchronously with `MsgReply`. If a job times out, is signal-unblocked (`io_unblock`), or its client exits (`io_close_ocb`), `cancel_inflight` and `recover_device` run `reset` and `init` before any next access.
   - On `tiny_mlp`, `DCMD_VNPU_SUBMIT_OP` runs `vnpu_engine_execute` synchronously until `VNPU_STEP_POLL_ANY` observes `STAT_DONE` or `STAT_ERR`, then replies directly.
6. **Signal-driven shutdown**: `block_stop_signals()` blocks `SIGTERM` and `SIGINT` on the dispatch thread while `stop_thread()` waits in `sigwait` and wakes the loop via `MsgSendPulse`, so `shutdown_once()` runs the backend's `shutdown` recipe once on the dispatch thread before `release_mappings()` detaches interrupts and unmaps BARs.

## 7. Boot the QNX demo

This is the guest half of the codelab. If you do not have a QNX SDP 8.0 installed, compare the expected output below with the recorded guest logs in [`submission/evidence/guest_log_markers.txt`](../submission/evidence/guest_log_markers.txt) (key markers) and [`submission/evidence/guest_log_full.txt`](../submission/evidence/guest_log_full.txt) (complete serial log).

The command builds both Resource Managers, the tests, `libvnpu.a`, and `vnpu-client`, creates an IFS, boots QNX 8.0 with both vNPU PCI devices, and checks the serial log:

```bash
export QNX_SDP=../qnxsdp-8.0.6
export QEMU=../qemu-8.2.2/build/qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
```

The important output is two sections. `vnpu-h20` is the marker-view label; the QEMU device and the raw driver log still say `vnpu-pci`.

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

These lines demonstrate that:

- QNX discovered both PCI devices (`1234/8020` and `1234/8030`);
- each generated backend completed its lifecycle recipe (`probe`, `reset`, `init`, `shutdown`);
- `h20_lite` submitted through a 32-byte BAR2 descriptor and completed with one MSI vector, while `tiny_mlp` completed by polling;
- the same `vnpu-client` binary ran the same four checked operations on both device nodes;
- each runtime contract ID matches its generated manifest.

`python3 tests/qnx/test_l3.py --print-log` prints the raw serial log. There the `h20_lite` driver lines still start with `vnpu-pci:`, both client runs print `VNPU CLIENT PASS`, and each cancelled in-flight `h20_lite` job (timeout, signal unblock, or killed client) prints `vnpu-pci: RECOVERY PASS reason=...` (`close` or `unblock` for a killed client) before the next ordinary submit succeeds.

The codelab is done when both sections above print `TEST PASSED` and Section 4 left `git status --short` empty.

The same boot, written out as a manual QEMU command (you do not need to run this if the command above already passed):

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

## 8. Where to go next

- Define a third chip or change an operation: [`AUTHORING.md`](AUTHORING.md).
- Reproduce only the short video flow: [`DEMO.md`](DEMO.md).
- Understand which suite owns a failure: [`../tests/PLAN.md`](../tests/PLAN.md).
- Review the complete hardware feature map: [`../tools/feature_and_test.md`](../tools/feature_and_test.md).
- Read the Resource Manager core and recipe interpreter: `qnx/driver/core/vnpu_resmgr.c` and `qnx/driver/core/vnpu_engine.c`.

## Troubleshooting

- `[STALE] generated outputs differ`: run `python3 tools/gen_vchip.py generate --spec chips/<chip>/spec.json` without `--check` for the affected chip.
- A validation error names a JSON field: correct that field in `spec.json` or `recipe.json`; generation writes nothing on invalid input.
- Part B QNX guest fails `INT8_DOT` with `EIO` (or `DOT STATUS=` error): QEMU was not rebuilt after regenerating `vnpu_tiny_mlp_hw_defs.h`, so the driver sends `0x12` while the old QEMU binary expects `0x10`. Rerun `install-qemu` and `ninja`, and remember to rerun them again after restoring `"0x10"`.
- `scripts/setup_qemu.sh` reports missing tools or QEMU `configure` reports missing libraries: on Debian/Ubuntu, install `build-essential curl ninja-build tar xz-utils libglib2.0-dev libpixman-1-dev pkg-config python3 python3-venv` and rerun the script.
- QEMU does not list the devices: rerun `install-qemu`, then rebuild QEMU. A model C file must be installed too, or the device will have no compute behavior.
- `QEMU not found`: set `QEMU` to the built `qemu-system-x86_64`.
- QNX is skipped: set `QNX_SDP` to a valid licensed SDP installation. If you do not have one yet, get QNX SDP 8.0 via QNX Everywhere or inspect [`submission/evidence/guest_log_markers.txt`](../submission/evidence/guest_log_markers.txt).
- QNX tools report a license or configuration error: run them as your normal user with a valid license and writable `~/.qnx`.
- The QNX guest sees only one PCI device: reinstall both devices (generated shells and models) into QEMU and rebuild.
- A manual QNX build says to source the environment: `source <sdp>/qnxsdp-env.sh` first.
