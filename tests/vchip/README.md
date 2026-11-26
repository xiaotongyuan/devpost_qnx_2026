# L2: vchip (qtest)

Starts `qemu-system` only and **does not load a guest OS**. The host accesses PCI config space and MMIO through qtest.

Requires a QEMU build that contains both devices (`vnpu-pci`, `vnpu-tiny-mlp`). Each device is a generated shell in `qemu/device/generated/` plus a handwritten model in `qemu/device/models/<chip>/`; `tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2` installs both, then rebuild with `ninja -C ../qemu-8.2.2/build qemu-system-x86_64`. After editing only a model, `install-qemu` and a rebuild are enough: no regenerate is needed, but rerun these tests.

```bash
cd qnx-vnpu-gen
# default: ../qemu-8.2.2/build/qemu-system-x86_64
python3 tests/vchip/test_vnpu.py
python3 tests/vchip/test_tiny_mlp.py
# or
QEMU=/path/to/qemu-system-x86_64 python3 tests/vchip/test_vnpu.py
```

`test_vnpu.py` runs 45 cases against the `h20_lite` device: PCI config and the MSI capability, BAR0 access rules, BAR2 SRAM and the reserved descriptor window, all four kernels of the handwritten model, descriptor validation (`T-VAL-*`), asynchronous `QEMUTimer` execution (`T-ASYNC-*`), and IRQ latching and MSI delivery (`T-IRQ-*`). `test_tiny_mlp.py` runs 9 cases against the doorbell-plus-poll `tiny_mlp` device. Nothing is skipped, so L2 is 54 tests in total. The tests read register offsets and bits from `qemu/device/generated/vnpu_<chip>_hw_defs.h` and exercise the generated shell and the handwritten model together as one QEMU device.

Test IDs: `T-PCI-*`, `T-REG-*`, `T-MEM-*`, `T-OP-*`, `T-VAL-*`, `T-ASYNC-*`, `T-IRQ-*` (see `tools/feature_and_test.md`).
