# Judging guide

A five-minute route to verify what this project claims, plus where the evidence lives. Every command runs from the repository root. Only Python 3.10+ and `gcc` are needed for the main route; QEMU and a QNX SDP are optional extras.

Links to the demo video and repository are in [`DEVPOST.md`](DEVPOST.md).

## What the project claims

Two user inputs per chip (`spec.json` from the hardware side, `recipe.json` from the software side) are turned into a generated QEMU PCIe device shell and a generated QNX backend; the QEMU device's compute behavior comes from a handwritten per-chip model. One handwritten Resource Manager core, one library (`libvnpu`), and one generic client then work unchanged on two different generated chips in QNX 8.0 — including two different submission modes (MMIO operand registers on `tiny_mlp`, a fixed 32-byte BAR2 descriptor on `h20_lite`) and two different completion modes (poll on `tiny_mlp`, one MSI vector on `h20_lite`).

It is a software model. It does not verify RTL or silicon, and it makes no performance claims.

## Five-minute route (no QNX needed)

| Minute | Do | You should see |
| --- | --- | --- |
| 0:00-1:00 | Read the top of [`../README.md`](../README.md): "How the system fits together" and "Inputs and outputs" | what is in scope and what is not; which files are inputs, generated, or handwritten |
| 1:00-2:00 | `scripts/run_demo.sh` (takes a few seconds) | four `[OK]` validate lines (two chips, spec + recipe each); two `[OK] generated outputs are current`; three IDs per chip; `PASS` for 7 + 65 L1 tests (72 in total) |
| 2:00-3:00 | Open `chips/h20_lite/spec.json` and `chips/tiny_mlp/spec.json` side by side, then `chips/tiny_mlp/recipe.json` | different PCI IDs, offsets, bit positions, opcodes, BAR2 sizes; the recipe names registers and bits and contains no offsets or opcodes |
| 3:00-4:00 | Run the two commands in the code block below | resolved numeric steps in the generated file (`0x20u`, `0x110u`, ...); **no matches** in the handwritten core and library |
| 4:00-5:00 | Read the QNX evidence without running QNX: `rg -n "def test_t_qnx_" tests/qnx/test_l3.py` and view the demo video | the L3 assertions: two `VNPU CLIENT PASS` from one binary, distinct combined IDs, `PROBE PASS` before and `SHUTDOWN PASS` after, IDs equal to the manifests |

Minute 3:00-4:00 commands:

```bash
sed -n '/tiny_mlp_int8_dot_steps/,/^};/p' qnx/driver/generated/tiny_mlp_backend.c
rg -n -i '0x8020|0x8030|h20|tiny_mlp|vnpu_mlp|vnpu0' qnx/driver/core qnx/lib
```

## No SDP? Read the recorded guest logs

| Read | You should see |
| --- | --- |
| [`evidence/guest_log_markers.txt`](evidence/guest_log_markers.txt) | the `--print-markers` view: `vnpu-h20` then `vnpu-tiny-mlp`, each with `PROBE PASS`, `ready contract=`, four task lines, `MSI vector=...` or `completion poll`, and `SHUTDOWN PASS` |
| [`evidence/guest_log_full.txt`](evidence/guest_log_full.txt) | the full serial log of one QNX 8.0 guest run, including `H20 DESCRIPTOR MSI PASS`, `TINY POLL PASS`, the three `vnpu-pci: RECOVERY PASS reason=...` lines, `H20 RECOVERY ALL PASS`, and two `VNPU CLIENT PASS` lines |
| "QNX evidence map" in [`../README.md`](../README.md#qnx-evidence-map) | each QNX feature (Resource Manager, `devctl`, `pci-server`, MSI via `InterruptAttachEvent` + `SIGEV_PULSE`, cancel recovery, signal-driven shutdown, IFS startup script) mapped to the file, function, and guest-log line |

The `contract=` values in the logs can be compared with `combined_backend_id` in `chips/*/generated/manifest.json`.

## Optional extras

### With a custom QEMU build (about 2 more minutes)

```bash
scripts/run_demo.sh --l2
```

Expected: `Ran 45 tests ... OK` and `Ran 9 tests ... OK` (54 in total), with no skips. These tests drive each QEMU device (generated shell plus handwritten model) through qtest, with no guest OS — including descriptor validation, asynchronous `QEMUTimer` execution, and MSI delivery on `h20_lite`. Build steps: [`../tutorial/CODELAB.md`](../tutorial/CODELAB.md), "Build QEMU with the generated shells and models."

### With a licensed QNX SDP 8.0 (about 2 more minutes after the first build)

```bash
scripts/run_demo.sh --qnx
# or only the guest, with key markers:
python3 tests/qnx/test_l3.py --print-markers
```

`--print-markers` prints two sections, `vnpu-h20` then `vnpu-tiny-mlp`. That screen name is only the demo label; the QEMU device and the raw driver log still say `vnpu-pci`. Each section is `vid/did` (`1234/8020` or `1234/8030`), `PROBE PASS`, a `ready contract=` line, four task lines (NOP, `INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10`, `RELU [ff,00,02,fd] -> [00,00,02,00]`, `MATMUL_4X4 identity * [1..16] = [1..16]`), then either `MSI vector=256 attached desc_len=32` or `completion poll`, then `SHUTDOWN PASS` and `TEST PASSED`. The raw log (`--print-log`) still has `UNSUPPORTED ENOTSUP NO-MMIO PASS`, `H20 DESCRIPTOR MSI PASS`, `TINY POLL PASS`, three cancel-recovery cases (`vnpu-pci: RECOVERY PASS reason=timeout` and `reason=unblock` (or `close`, depending on which the kernel delivers first), then `H20 TIMEOUT RECOVERY PASS`, `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`, `H20 RECOVERY ALL PASS`), and two `VNPU CLIENT PASS` lines (`caps=0xf`, `status=0x1`). The command then prints `Ran 13 tests ... OK`. The script fails if those guest markers are missing, so a skipped run cannot pass.

### Change something and watch (about 5 minutes)

Section 4 of [`../tutorial/CODELAB.md`](../tutorial/CODELAB.md) raises a poll bound in one recipe, then shows: `generate --check` goes stale, `hardware_contract_id` stays the same while `recipe_profile_id` and `combined_backend_id` change, and a restore returns everything to the baseline.

## Key files and what they prove

| File | Why it matters |
| --- | --- |
| `chips/<name>/spec.json`, `chips/<name>/recipe.json` | the two user inputs |
| `tools/gen_vchip.py`, `tools/schema.py`, `tools/recipe.py` | validator, recipe compiler, generator, ID computation |
| `qemu/device/generated/vnpu_<chip>.c`, `qemu/device/generated/vnpu_<chip>_hw_defs.h` | generated QEMU device shell and hardware header per chip (committed so they can be reviewed and checked) |
| `qemu/device/models/<chip>/vnpu_<chip>_model.c` | handwritten behavioral model per chip: descriptor/register decode, validation, and the kernels; never written by the generator |
| `qnx/driver/generated/*_backend.c` | generated per-chip resolved step tables |
| `chips/*/generated/manifest.json` | hardware, recipe, and combined IDs |
| `qnx/driver/core/vnpu_resmgr.c`, `vnpu_engine.c` | the one handwritten, chip-independent core |
| `qnx/lib/libvnpu.h`, `libvnpu.c` | public runtime API |
| `tests/qnx/vnpu_client.c` | the generic client; it includes only `libvnpu.h` |
| `tests/generator/test_schema.py` | L1: validation, recipe, ID, and no-chip-identity-in-core tests |
| `tests/vchip/*.py` | L2: QEMU device behaviour over qtest |
| `tests/qnx/test_l3.py` | L3: assertions on the QNX guest log |
| `tools/feature_and_test.md` | hardware feature catalog mapped to tests |
| `scripts/run_demo.sh`, `scripts/check_public_repo.py` | demo flow and repository hygiene check |
| `tutorial/DEMO.md` | clone through the QNX guest log shown in the demo video |
| `tutorial/CODELAB.md` | standalone from clone: guest log, then one recipe number restored |
| `tutorial/AUTHORING.md` | chip and recipe authoring, contract evolution |

## Claim-to-evidence map

| Claim | Where to verify |
| --- | --- |
| Two inputs are validated, including cross-references | `validate` output; L1 schema tests |
| Generated outputs are deterministic and current | `generate --check`; L1 tests |
| The core and library contain no chip identity | the `rg` command above; assertions in `tests/generator/test_schema.py` |
| One client binary works on two chips | two `VNPU CLIENT PASS` lines; `tests/qnx/test_l3.py` |
| Lifecycle recipes run | `PROBE PASS` / `SHUTDOWN PASS` in the guest log; `test_t_qnx_10_*` |
| Guest and generator agree on identity | `contract=` values equal `combined_backend_id` in the manifests; `test_t_qnx_11_*` |
| Unsupported logical operations are refused before MMIO | `UNSUPPORTED ENOTSUP NO-MMIO PASS`; `test_t_qnx_09_*` |
| h20 completes by descriptor + MSI, tiny_mlp by poll | `H20 DESCRIPTOR MSI PASS`, `MSI vector=`, `TINY POLL PASS`, `completion poll`; `test_t_qnx_09_*`; L2 `T-ASYNC-*`/`T-IRQ-*` |
| A cancelled job is quiesced before the next command | `vnpu-pci: RECOVERY PASS reason=...`, `H20 RECOVERY ALL PASS`; `test_t_qnx_12_*` |
| No proprietary material is in the repository | `python3 scripts/check_public_repo.py`; `.gitignore` |

## What not to expect

- No RTL, silicon, timing, or performance results; `exec-delay-ns` is a constant virtual timer.
- No DMA or NoC model (BAR2 PIO staging is not DMA); the 32-byte descriptor is a parameter block, not microcode or a kernel binary; templates cannot nest.
- Not a generic PCIe protocol generator or an arbitrary-NPU framework, and not AI inference: the guest runs four small INT8 kernels (NOP, dot product, RELU, 4x4 matmul) on both chips, implemented in the handwritten models rather than the generator.
- No QNX SDP, license, or IFS image in the repository. L3 needs your own licensed SDP; without it, use the L1 route and the demo video.
