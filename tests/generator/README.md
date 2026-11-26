# L1: generator tests

No QEMU, no QNX.

Generate the outputs for the `h20_lite` chip. The committed generated QEMU shell and header live in `qemu/device/generated/`; the chip's own `generated/` directory holds only `manifest.json`:

```bash
cd qnx-vnpu-gen
python3 tools/gen_vchip.py generate --spec chips/h20_lite/spec.json
```

This produces:

- `qemu/device/generated/vnpu_h20_lite.c` (the QEMU device shell, compiled into QEMU)
- `qemu/device/generated/vnpu_h20_lite_hw_defs.h` (hardware definitions and the model hook ABI)
- `chips/h20_lite/generated/manifest.json` (hardware / recipe / combined backend IDs)
- `qnx/driver/generated/h20_lite_backend.c` (resolved descriptor and recipe step tables; no Resource Manager mechanism)

`generate --check` also reports known superseded outputs (for example an old `chips/<name>/generated/hw_defs.h`) as `[OBSOLETE]`, and plain `generate` removes them. The QEMU shell and header come only from `spec.json`; compute behavior lives in the handwritten model `qemu/device/models/h20_lite/vnpu_h20_lite_model.c`, which the generator never writes, checks, or deletes. The common QNX core in `qnx/driver/core/` is not generated per chip. When `--recipe` is omitted the generator uses `recipe.json` beside the spec.

The reviewed reference copies are one header per chip under **`golden/`** (committed):

- `tests/generator/golden/h20_lite/vnpu_h20_lite_hw_defs.h`
- `tests/generator/golden/tiny_mlp/vnpu_tiny_mlp_hw_defs.h`

After a deliberate change to the spec or the generator: run `gen_vchip.py` for each affected chip, review the headers, then copy each changed `qemu/device/generated/vnpu_<chip>_hw_defs.h` into `golden/<chip>/`.

```bash
python3 tests/generator/test_headers.py   # 7 tests: canonical outputs, header contents, golden files, shell hook ABI (T-GEN-01..07)
python3 tests/generator/test_schema.py    # 65 tests: validation, recipes, IDs, --check, install-qemu, shell/model split
```

Together they are the 72 L1 tests. `test_headers.py` regenerates into `qemu/device/generated/` and compares the result with the golden files byte for byte. It also checks that a chip's `generated/` directory holds only `manifest.json`, that the shell exposes the model hook ABI and contains no kernel code, and that no legacy file names exist. `test_schema.py` also pins that `tools/kernels.py` does not exist, that `install-qemu` copies generated shells together with model C files and rejects basename conflicts, and that generation leaves `qemu/device/models/` alone. A few fixtures there deliberately use legacy names (`vnpu_pci.c`, `hw_defs.h`, `drv_defs.h`, `vnpu_pci_model.c`) to prove those files are removed or rejected.
