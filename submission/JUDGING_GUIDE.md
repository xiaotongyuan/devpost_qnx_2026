# Judging guide

The shortest route to verify the project. Run every command from the repository root. The main route needs only Python 3.10+ and `gcc`.

**The claim:** two JSON files per chip generate a QEMU PCIe device shell and a QNX backend. One handwritten Resource Manager, one library (`libvnpu`), and one client binary then run unchanged on two different chips in QNX 8.0. `h20_lite` uses a BAR2 descriptor and one MSI vector; `tiny_mlp` uses MMIO operand registers and polling.

Scope limits are in one place: the "Honest boundary" section of [`../README.md`](../README.md#honest-boundary).

## Five minutes, no QNX needed

| Step | Do | You should see |
| --- | --- | --- |
| 1 | `scripts/run_demo.sh` (a few seconds) | four `[OK]` validate lines (spec + recipe for two chips); two `[OK] generated outputs are current`; three IDs per chip; `PASS` for 7 + 65 L1 tests (72) |
| 2 | Open `chips/h20_lite/spec.json` and `chips/tiny_mlp/spec.json` side by side, then `chips/tiny_mlp/recipe.json` | different PCI IDs, offsets, bit positions, opcodes, BAR2 sizes; the recipe names registers and bits but has no offsets or opcodes |
| 3 | Run the two commands below | resolved numeric steps in the generated backend (`0x20u`, `0x110u`, ...); **no matches** in the handwritten core and library |
| 4 | Read [`evidence/guest_log_markers.txt`](evidence/guest_log_markers.txt), or watch the [demo video](https://www.youtube.com/watch?v=CD-K2z5xO6w) | `vnpu-h20` then `vnpu-tiny-mlp`, each with `PROBE PASS`, `ready contract=`, four task lines, `MSI vector=...` or `completion poll`, and `SHUTDOWN PASS` |

```bash
sed -n '/tiny_mlp_int8_dot_steps/,/^};/p' qnx/driver/generated/tiny_mlp_backend.c
rg -n -i '0x8020|0x8030|h20|tiny_mlp|vnpu_mlp|vnpu0' qnx/driver/core qnx/lib
```

The `contract=` values in the log equal `combined_backend_id` in `chips/*/generated/manifest.json`.

[`evidence/guest_log_full.txt`](evidence/guest_log_full.txt) is the full serial log of one guest run. It also shows `H20 DESCRIPTOR MSI PASS`, `TINY POLL PASS`, three `vnpu-pci: RECOVERY PASS reason=...` lines, `H20 RECOVERY ALL PASS`, and two `VNPU CLIENT PASS` lines. The "QNX evidence map" in [`../README.md`](../README.md#qnx-evidence-map) maps each QNX feature to its file, function, and log line.

## With a QEMU build (about 2 more minutes)

Build QEMU with `scripts/setup_qemu.sh`, then:

```bash
scripts/run_demo.sh --l2
```

Expected: `Ran 45 tests ... OK` and `Ran 9 tests ... OK` (54), no skips. These drive both QEMU devices over qtest without a guest OS, including descriptor validation, `QEMUTimer` execution, and MSI on `h20_lite`.

## With a QNX SDP 8.0 (about 2 more minutes after the first build)

```bash
scripts/run_demo.sh --qnx
# or only the guest, with key markers:
python3 tests/qnx/test_l3.py --print-markers
```

Expected: two sections, `vnpu-h20` then `vnpu-tiny-mlp` (the raw driver log says `vnpu-pci` for h20). Each has `PROBE PASS`, `ready contract=`, four task lines (`NOP`, `INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10`, `RELU [ff,00,02,fd] -> [00,00,02,00]`, `MATMUL_4X4 identity * [1..16] = [1..16]`), then `MSI vector=256 attached desc_len=32` or `completion poll`, then `SHUTDOWN PASS` and `TEST PASSED`. The run ends with `Ran 14 tests ... OK` (12 guest tests plus 2 marker and path tests). It fails if guest markers are missing, so a skipped run cannot pass.

## Change something and watch (about 5 minutes)

[`../tutorial/CODELAB.md`](../tutorial/CODELAB.md), hands-on exercises on `tiny_mlp`:

- **Part A** raises a poll bound in `recipe.json`. `generate --check` goes stale; `recipe_profile_id` and `combined_backend_id` change; `hardware_contract_id` stays the same.
- **Part B** changes the `OP_INT8_DOT_PRODUCT` opcode in `spec.json`. `hardware_contract_id` and `combined_backend_id` change; `recipe_profile_id` stays the same. After rebuilding QEMU, the unchanged QNX client still passes on both chips.

## Claim to evidence

| Claim | Where to verify |
| --- | --- |
| Both inputs are validated, including cross-references | `validate` output; `tests/generator/test_schema.py` |
| Generated outputs are deterministic and current | `generate --check`; L1 |
| The core and library contain no chip identity | the `rg` command above; `tests/generator/test_schema.py` |
| One client binary works on two chips | two `VNPU CLIENT PASS` lines; `tests/qnx/test_l3.py` |
| Lifecycle recipes run | `PROBE PASS` / `SHUTDOWN PASS`; `test_t_qnx_10_*` |
| Guest and generator agree on identity | `contract=` equals `combined_backend_id`; `test_t_qnx_11_*` |
| Unsupported operations are refused before MMIO | `UNSUPPORTED ENOTSUP NO-MMIO PASS`; `test_t_qnx_09_*` |
| h20 completes by descriptor + MSI, tiny_mlp by polling | `H20 DESCRIPTOR MSI PASS`, `MSI vector=`, `TINY POLL PASS`, `completion poll`; `test_t_qnx_09_*`; L2 `T-ASYNC-*` / `T-IRQ-*` |
| A cancelled job is quiesced before the next command | `vnpu-pci: RECOVERY PASS reason=...`, `H20 RECOVERY ALL PASS`; `test_t_qnx_12_*` |

## Key files

| File | Role |
| --- | --- |
| `chips/<name>/spec.json`, `chips/<name>/recipe.json` | the two inputs |
| `tools/gen_vchip.py`, `tools/schema.py`, `tools/recipe.py` | validator, recipe compiler, generator, IDs |
| `qemu/device/generated/vnpu_<chip>.c`, `vnpu_<chip>_hw_defs.h` | generated QEMU shell and header |
| `qemu/device/models/<chip>/vnpu_<chip>_model.c` | handwritten behavioral model; never written by the generator |
| `qnx/driver/generated/*_backend.c` | generated resolved step tables |
| `qnx/driver/core/vnpu_resmgr.c`, `vnpu_engine.c` | the one handwritten, chip-independent core |
| `qnx/lib/libvnpu.h`, `libvnpu.c` | public runtime API |
| `tests/qnx/vnpu_client.c` | the generic client; includes only `libvnpu.h` |
| `tests/vchip/*.py`, `tests/qnx/test_l3.py` | L2 qtest, L3 guest-log assertions |
