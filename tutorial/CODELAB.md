# QNX 8.0 Codelab: Build, Drive, and Evolve a Virtual PCIe NPU

Follow this page once, from top to bottom. [`DEMO.md`](DEMO.md) is the shorter video-reproduction path.

You are done when the restored hardware contract passes the QNX guest tests and `git status --short` is empty.

## What you will learn

- Generate QEMU and QNX code from a hardware `spec.json` and a software `recipe.json`.
- Change software policy without changing the hardware contract.
- Build and test two QEMU PCIe vNPUs: `h20_lite` and `tiny_mlp`.
- See how QNX maps each device and exposes it through `/dev`.
- Change an opcode from `0x10` to `0x12` while the unchanged `vnpu-client` still passes.

For the project's scope limits, read [Honest boundary](../README.md#honest-boundary).

## Rough time

| Section | Activity | Rough time |
| --- | --- | --- |
| Clone and check the host | Clone and run L1 | A few minutes |
| Generate and inspect | Regenerate and inspect contracts | A few minutes |
| Part A: change software policy | Change a poll bound, inspect IDs, restore | A few minutes |
| Build QEMU and run L2 | Download, configure, build, and qtest | Longest step on the first build |
| How QNX sees each device | Read the guest data path | A few minutes |
| Boot the QNX guest | Build the IFS and run L3 | A few minutes after prerequisites are ready |
| Part B: change the hardware contract | Change the opcode, rebuild, run L3, restore | Roughly one incremental rebuild and two guest runs |

Times vary by host. The first QEMU build is the long one. A first build after `install-qemu` populates a fresh QEMU tree is also long. Later builds compile only changed files.

## Prerequisites

- Linux `x86_64`, Python 3.10 or newer, `gcc`, and `git`.
- For QEMU: `ninja` and QEMU's build libraries. On Debian/Ubuntu: `build-essential curl ninja-build tar xz-utils libglib2.0-dev libpixman-1-dev pkg-config python3 python3-venv`.
- For the guest: a licensed QNX SDP 8.0 with `qcc` and `mkifs`. QNX Everywhere provides it for non-commercial use: [Get started](https://qnx.software/en/developers/get-started/qnx-everywhere).

The commands use this layout:

```text
<workspace>/
  qnx-vnpu-gen/
  qemu-8.2.2/
  qnxsdp-8.0.6/
```

Set `QEMU` and `QNX_SDP` to other paths if needed.

## 1. Clone and check the host

You will validate both chips and run L1. You are done when the last line says `Layers run: L1`.

```bash
git clone https://github.com/xiaotongyuan/devpost_qnx_2026 qnx-vnpu-gen
cd qnx-vnpu-gen
python3 --version
gcc --version
scripts/run_demo.sh
```

L1 has 72 tests: 7 header tests plus 65 schema and generator tests.

## 2. Generate and inspect

You will regenerate both devices and inspect the hardware/software split. You are done when both checks say `[OK]` and `git status --short` prints nothing.

```bash
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json --check
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

Each `spec.json` owns PCI, BAR, register, bit, and hardware-operation facts. Each adjacent `recipe.json` owns the device node, lifecycle, and logical-operation steps.

```bash
cat chips/tiny_mlp/spec.json
cat chips/tiny_mlp/recipe.json
grep -n 'tiny_mlp_int8_dot_steps' qnx/driver/generated/tiny_mlp_backend.c
cat chips/tiny_mlp/generated/manifest.json
```

Generation writes:

- a QEMU shell and hardware header under `qemu/device/generated/`;
- a QNX backend under `qnx/driver/generated/`;
- `chips/<name>/generated/manifest.json`.

It does not change handwritten models under `qemu/device/models/`. The manifest records `hardware_contract_id`, `recipe_profile_id`, and `combined_backend_id`.

## 3. Part A: change software policy

You will change one recipe value and restore it. You are done when the hardware ID stayed fixed and the final `git status --short` is empty.

In `chips/tiny_mlp/recipe.json`, change the `doorbell` template's `"max_iterations": 10000` to `20000`.

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
```

Expected: `[STALE] generated outputs differ`.

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
git diff -- chips/tiny_mlp/generated/manifest.json
```

`recipe_profile_id` and `combined_backend_id` change. `hardware_contract_id`, the QEMU shell, and the hardware header do not.

Change `20000` back to `10000`, then restore generated output:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

Expected: `[OK] generated outputs are current for chips/tiny_mlp/spec.json` and an empty status.

## 4. Build QEMU and run L2

You will build QEMU 8.2.2 with both vNPUs and run hardware-behavior tests. You are done when both device names appear and all 54 L2 tests pass.

### Quick path

```bash
scripts/setup_qemu.sh
```

The script downloads QEMU when needed, installs both devices, configures a new build directory, builds `qemu-system-x86_64`, and checks both names. Use `--qemu-dir <path>` for another source tree.

### Manual path

Use this instead if QEMU 8.2.2 is already unpacked:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
mkdir -p ../qemu-8.2.2/build
(cd ../qemu-8.2.2/build && ../configure --target-list=x86_64-softmmu)
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

Configure only a new build directory. `install-qemu` leaves `meson.build` and installed generated/model files untouched when their content is unchanged. Ninja therefore recompiles only what changed.

Check the device names:

```bash
../qemu-8.2.2/build/qemu-system-x86_64 -device help 2>&1 | grep vnpu
```

```text
vnpu-pci
vnpu-tiny-mlp
```

Run L2:

```bash
scripts/run_demo.sh --l2
```

L2 has 54 tests: 45 for `h20_lite` and 9 for `tiny_mlp`. It covers PCI discovery, registers, BAR2 SRAM, descriptors, asynchronous work, MSI, and modeled operations.

## 5. How QNX sees each device

You will trace the guest path before booting it. You are done when you can connect PCI discovery to `/dev/vnpu0` and `/dev/vnpu_mlp0`.

1. `pci-server` discovers `1234:8020` (`h20_lite`) and `1234:8030` (`tiny_mlp`).
2. Each user-space Resource Manager attaches its device and maps BAR0/BAR2 with `mmap_device_memory`.
3. The common core runs the generated backend's `probe`, `reset`, and `init` recipes, then registers `/dev/vnpu0` or `/dev/vnpu_mlp0`.
4. `vnpu-client` calls `libvnpu`, which sends `devctl` requests to the Resource Manager.
5. `h20_lite` submits a 32-byte BAR2 descriptor. `InterruptAttachEvent` delivers MSI as a `SIGEV_PULSE`; the Resource Manager replies asynchronously. Timeout, unblock, or client exit triggers reset and recovery.
6. `tiny_mlp` writes MMIO operands and polls for completion.
7. On `SIGTERM` or `SIGINT`, each Resource Manager runs its `shutdown` recipe and releases mappings.

The detailed implementation is in `qnx/driver/core/vnpu_resmgr.c`, `qnx/driver/core/vnpu_engine.c`, and `qnx/lib/libvnpu.c`.

## 6. Boot the QNX guest

You will establish a baseline before changing hardware. You are done when both chips print `TEST PASSED`, then unittest prints `Ran 14 tests` and `OK`.

```bash
export QNX_SDP=../qnxsdp-8.0.6
export QEMU=../qemu-8.2.2/build/qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
```

L3 runs 14 tests: 12 guest tests plus 2 marker/path tests. The important guest output is:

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

Print the raw serial log when you need recovery details:

```bash
python3 tests/qnx/test_l3.py --print-log
```

It includes `VNPU CLIENT PASS` for both nodes and `RECOVERY PASS` after cancelled `h20_lite` work.

Without a QNX SDP, compare the output with [`guest_log_markers.txt`](../submission/evidence/guest_log_markers.txt) and [`guest_log_full.txt`](../submission/evidence/guest_log_full.txt). A recorded log is evidence, not a local pass.

The test command above is enough. Its manual equivalent is:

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

Use `-enable-kvm -cpu host` only when `/dev/kvm` is readable and writable. Exit QEMU with Ctrl-A, then X. More details are in [`tests/qnx/README.md`](../tests/qnx/README.md).

## 7. Part B: change the hardware contract

You will change the INT8 dot-product opcode, rebuild QEMU, and rerun the same guest client. You are done after the changed and restored contracts both pass L3 and `git status --short` is empty.

First confirm that the model and client use symbolic operations:

```bash
grep -n 'VNPU_TINY_MLP_OP_INT8_DOT_PRODUCT' qemu/device/models/tiny_mlp/vnpu_tiny_mlp_model.c
grep -n 'VNPU_API_OP_INT8_DOT' tests/qnx/vnpu_client.c
```

In `chips/tiny_mlp/spec.json`, change `OP_INT8_DOT_PRODUCT` from `"0x10"` to `"0x12"`.

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
git diff --stat
git diff -- chips/tiny_mlp/generated/manifest.json qemu/device/generated/ qnx/driver/generated/
```

Three generated files change:

1. `vnpu_tiny_mlp_hw_defs.h` changes the opcode to `0x12`.
2. `tiny_mlp_backend.c` changes the resolved operation and backend ID.
3. The manifest changes `hardware_contract_id` and `combined_backend_id`; `recipe_profile_id` stays fixed.

The QEMU shell, handwritten model, common QNX core, library, and client do not change.

Run L1. It stays green because tests read the opcode and contract IDs from the live spec.

```bash
python3 tests/generator/test_headers.py
python3 tests/generator/test_schema.py
```

Expected: 7 + 65 = 72 passing tests.

Install the changed header, rebuild QEMU, and rerun L3:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
```

`install-qemu` changes only content that differs. Ninja recompiles the affected QEMU files. The QNX test rebuilds the backend, but `vnpu-client` has no generated hardware dependency. It still prints the INT8 result `10`, both chips print `TEST PASSED`, and unittest prints `Ran 14 tests` and `OK`.

Restore `"0x12"` to `"0x10"`, then regenerate, reinstall, rebuild, and re-verify:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
python3 tests/qnx/test_l3.py --print-markers
git status --short
```

Expected: both chips print `TEST PASSED`, unittest prints `Ran 14 tests` and `OK`, and status is empty.

## Where to go next

- Define or modify a chip: [`AUTHORING.md`](AUTHORING.md).
- Reproduce only the video: [`DEMO.md`](DEMO.md).
- Find the owner of a failed test: [`tests/PLAN.md`](../tests/PLAN.md).
- Review feature coverage: [`feature_and_test.md`](../tools/feature_and_test.md).

## Troubleshooting

- `[STALE] generated outputs differ`: run `python3 tools/gen_vchip.py generate --spec chips/<chip>/spec.json`, then rerun `--check`.
- A validation error names a JSON field: fix that field in `spec.json` or `recipe.json`. Invalid input writes nothing.
- Part B fails `INT8_DOT` with `EIO` or `DOT STATUS=`: QEMU and the generated backend disagree on `0x10` versus `0x12`. Rerun `install-qemu`, rebuild QEMU, and repeat these steps after restoring `0x10`.
- `scripts/setup_qemu.sh` or QEMU configure reports missing tools: install the Debian/Ubuntu packages listed under Prerequisites.
- QEMU lists no vNPU devices: rerun `install-qemu` and rebuild. The model C files must also be installed or the devices have no compute behavior.
- `QEMU not found`: set `QEMU` to the built `qemu-system-x86_64`.
- QNX is skipped: set `QNX_SDP` to a valid licensed SDP, or inspect the linked recorded logs. A skipped run is not a pass.
- QNX reports a license or configuration error: run as your normal user with a valid license and writable `~/.qnx`.
- The guest sees only one PCI device: reinstall both generated shells and models, then rebuild QEMU.
- A manual QNX build asks for the environment: run `source <sdp>/qnxsdp-env.sh`.
