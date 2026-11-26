# QEMU device sources

Each chip is one tool-owned generated shell plus one user-owned handwritten behavioral model.

```text
qemu/device/
  generated/                         tool-owned: do not edit by hand
    vnpu_<chip>.c                    QEMU device shell
    vnpu_<chip>_hw_defs.h            hardware definitions and plain-C model hook ABI
  models/<chip>/                     user-owned: the generator never touches these
    vnpu_<chip>_model.c              handwritten behavioral model
```

`tools/gen_vchip.py` writes exactly the two files under `generated/` for each chip, from the hardware spec only. There is no other generated header or register table. Recipe profiles do not change the QEMU device.

| Spec | QEMU type | Generated shell | Handwritten model | Submission / completion |
| --- | --- | --- | --- | --- |
| `chips/h20_lite` | `vnpu-pci` | `generated/vnpu_h20_lite.c` + `generated/vnpu_h20_lite_hw_defs.h` | `models/h20_lite/vnpu_h20_lite_model.c` | 32-byte BAR2 descriptor, `QEMUTimer` async execution, one MSI vector |
| `chips/tiny_mlp` | `vnpu-tiny-mlp` | `generated/vnpu_tiny_mlp.c` + `generated/vnpu_tiny_mlp_hw_defs.h` | `models/tiny_mlp/vnpu_tiny_mlp_model.c` | MMIO operand registers, polled completion |

## Who owns what

The generated shell owns PCI config space, the QOM type, BAR0 register semantics, register defaults and reset, the BAR2 `MemoryRegion`, the completion timer, MSI, the model-hook dispatch, and `finish`.

The handwritten model owns behavior:

- `h20_lite`: snapshot the BAR2 descriptor on START, decode and validate it, run the ops, and call `finish`.
- `tiny_mlp`: read the operand registers on START, run the ops, and call `finish`.

A model includes only `vnpu_<chip>_hw_defs.h` and reaches the device through `bar0_read` / `bar0_write`, one bounded `bar2_span`, `get_model_data` / `set_model_data`, `schedule_complete`, and `finish`. It registers a hook table with `vnpu_<chip>_register_model()`. Per-register `on_reg_*_read` / `on_reg_*_write` hooks default to NULL. A chip may later have more than one model C file in its `models/<chip>/` directory.

Kernel names in `spec.json` are capability names that the recipe validator checks. They do not make the generator implement compute.

`generate` and `generate --check` never create, modify, or delete anything under `models/`. Changing a model does not require regeneration.

## Install and run

`tools/gen_vchip.py install-qemu` copies `generated/` and every `models/` C and header file into `hw/misc` of a QEMU tree and updates its `meson.build`. Two sources with the same basename are an error. After editing a model: run `install-qemu`, rebuild QEMU, then rerun L2 and L3.

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

`vnpu-pci` exposes an `exec-delay-ns` property (default 100000) controlling the virtual completion delay. It is a constant timer, not a timing model.

```text
-machine q35 -device vnpu-pci
-machine q35 -device vnpu-tiny-mlp
```

L2 qtest lives in `tests/vchip/` and does not boot a guest OS.
