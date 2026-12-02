# Contributing

Thanks for looking at QNX-vNPU-Gen. This is a small prototype, so the process is short.

## Ground rules

- Write code, comments, docs, and commit messages in English.
- Do not commit QNX SDP files, QEMU source or build trees, IFS images, cross-compiled binaries, object files, static libraries, or license files. `.gitignore` covers them; `scripts/check_public_repo.py` verifies it.
- Do not hand-edit generated files (`qemu/device/generated/vnpu_<chip>.c`, `qemu/device/generated/vnpu_<chip>_hw_defs.h`, `qnx/driver/generated/*`, `qnx/driver/vnpu_devctl.h`, `chips/*/generated/manifest.json`). Change `spec.json`, `recipe.json`, or the generator, then regenerate.
- Behavioral models in `qemu/device/models/<chip>/vnpu_<chip>_model.c` are handwritten and user-owned; edit them directly. The generator never writes or checks them.
- Keep claims honest. The project models BAR2 SRAM tensor endpoints in software: MMIO doorbell plus polled completion (`tiny_mlp`), or a fixed 32-byte BAR2 descriptor plus one-vector MSI completion (`h20_lite`). Do not describe it as RTL verification, DMA/NoC support, native kernel-binary execution, a performance model, or a general NPU framework.

## Set up

Python 3.10+ and `gcc` are enough for input and generator-contract checks (L1). Optional: a custom QEMU build for hardware-behavior checks (L2) and a licensed QNX SDP 8.0 for integration checks (L3), both kept outside the repository. See `README.md`, `tutorial/README.md`, and `tutorial/AUTHORING.md`.

## Making a change

1. Pick the layer you are changing.

   | You change | Regenerate | Then run |
   | --- | --- | --- |
   | `spec.json` | `python3 tools/gen_vchip.py generate --spec chips/<name>/spec.json` | L1, `install-qemu` and rebuild QEMU, L2, L3 |
   | `recipe.json` | same command | L1, L3 |
   | `tools/*.py` | both chips | L1, then `install-qemu`, rebuild, L2/L3 if outputs changed |
   | `qemu/device/models/<chip>/*` | nothing (no regenerate) | `install-qemu`, rebuild QEMU, L2, L3 |
   | `qnx/driver/core`, `qnx/lib` | nothing | L1, L3 |

2. Regenerate and check that nothing is stale (skip this step for a model-only change):

   ```bash
   python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json
   python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
   python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json --check
   python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
   ```

3. Run the tests you can: `scripts/run_demo.sh` always; add `--l2` / `--qnx` when you have QEMU / a QNX SDP. Say in the pull request which layers you ran.

4. Run `python3 scripts/check_public_repo.py`.

## Tests

- Tests are independent evidence. When a test fails after a generator change, first decide whether the generator or the expectation is wrong; do not edit the expectation just to turn the run green.
- Golden headers in `tests/generator/golden/<chip>/vnpu_<chip>_hw_defs.h` change only on deliberate hardware changes. Review the diff against `qemu/device/generated/`, then copy the new file in.
- New behaviour needs a test in the layer that can observe it (see `tests/PLAN.md`). New hardware rules also get an entry in `tools/feature_and_test.md`.
- If a change alters guest-visible output, keep the markers the demo relies on: `PROBE PASS`, `MSI vector=`, `completion poll`, `H20 DESCRIPTOR MSI PASS`, `TINY POLL PASS`, `RECOVERY PASS`, `H20 RECOVERY ALL PASS`, `VNPU CLIENT PASS`, the `task node=` lines, `SHUTDOWN PASS`, and the `contract=` IDs. `--print-markers` groups them into a `vnpu-h20` section and a `vnpu-tiny-mlp` section; the raw driver prefix for h20 remains `vnpu-pci`.

## Style

- Python: standard library only, type hints where they help, deterministic output (sorted keys, no timestamps).
- C: follow the style of the surrounding file. The Resource Manager core must stay chip-independent; chip facts belong in the generated backend. QEMU compute behavior belongs only in the handwritten model, never in the generator.
- Docs: short, concrete, command-first. Every command in a doc should run from the repository root as written.

## Reporting problems

Open an issue with the command you ran, the output, your Python / QEMU / QNX SDP versions, and which layer failed. Do not attach SDP files, license files, or IFS images.
