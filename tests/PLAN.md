# Verification guide

The project has three independent verification boundaries. Choose the boundary that can directly observe the behavior you changed; do not use a higher-level end-to-end pass to hide a lower-level failure.

The CI shorthand `L1`, `L2`, and `L3` remains in scripts and logs, but it is not the product workflow:

- L1 means input and generator-contract verification.
- L2 means QEMU hardware-behavior verification.
- L3 means QNX integration verification.

No Linux guest is used. QEMU behavior tests use qtest without a guest OS, and integration tests boot QNX from an IFS.

## 1. Input and generator-contract verification

Use this boundary when changing:

- `spec.json` or `recipe.json` validation;
- schema normalization;
- recipe compilation or step resolution;
- the generated QEMU shell and hardware header (`qemu/device/generated/vnpu_<chip>.c` and `vnpu_<chip>_hw_defs.h`), backend tables, manifests, or contract IDs;
- `install-qemu` source collection (generated shells plus handwritten models) and the rule that generation never touches `qemu/device/models/`;
- deterministic generation and `--check`;
- host-checkable `libvnpu` argument validation.

Requirements: Python 3.10+ and `gcc`. QEMU and QNX are not required.

Run:

```bash
python3 tests/generator/test_headers.py
python3 tests/generator/test_schema.py
```

The shipped suites contain 7 header tests (`test_headers.py`) and 65 schema/generator tests (`test_schema.py`), 72 in total. The schema suite also pins the recipe step-order rules (a completion step after START, exactly one `read_result status` after the completion, `write_descriptor`→START→`wait_irq` for descriptor chips, `wait_irq` naming every IRQ bit) and the Resource Manager's cancel-recovery contract.

These tests are authored independently from generated output. They pin expected offsets, masks, backend rows, the shell/model split (the shell carries hooks and no kernel code), and error cases. Opcode numbers and `tiny_mlp` hardware contract IDs are read from the live spec so Codelab Part B (changing `OP_INT8_DOT_PRODUCT`) does not fail L1. A few fixtures deliberately use pre-split names (`vnpu_pci.c`, `hw_defs.h`, `drv_defs.h`) to prove that those files are cleaned up or rejected. If an intentional layout or `h20_lite` contract change breaks a golden expectation, inspect the generated difference and update the expectation deliberately.

This boundary cannot prove that the QEMU device, generated shell plus handwritten model, behaves correctly at runtime.

## 2. QEMU hardware-behavior verification

Use this boundary when changing:

- PCI identity, BAR sizing, PCI command behavior, or the MSI capability;
- legal and illegal MMIO access behavior;
- register reset values, access widths, holes, or bit semantics;
- BAR2 SRAM behavior, bounds, and the reserved descriptor window;
- descriptor snapshot, decode, validation, and kernel execution in the handwritten models;
- status transitions, asynchronous (`QEMUTimer`) completion, BUSY visibility, and MSI delivery.

Requirements: a QEMU build containing both devices, each a generated shell plus a handwritten model. No guest OS or QNX SDP is required.

After changing the generated shell (by regenerating) or a handwritten model (`qemu/device/models/<chip>/vnpu_<chip>_model.c`), reinstall and rebuild. A model-only change needs no regenerate:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

Run:

```bash
python3 tests/vchip/test_vnpu.py
python3 tests/vchip/test_tiny_mlp.py
```

Set `QEMU=/path/to/qemu-system-x86_64` when it is not at the default sibling path.

`test_vnpu.py` runs 45 cases against the `h20_lite` descriptor-plus-MSI device: PCI and MSI capability, BAR0 access rules, BAR2 SRAM, all four kernels, descriptor and operand validation (T-VAL-*), asynchronous execution (T-ASYNC-*), and IRQ cause/acknowledge/delivery (T-IRQ-*). Nothing is skipped.

`test_tiny_mlp.py` runs 9 cases (54 L2 tests in total) covering its shuffled offsets, shifted START/DONE bits, general-purpose RW register, RELU, 4x4 MATMUL, and an unknown-opcode error.

Hardware rules and their test IDs live in [`../tools/feature_and_test.md`](../tools/feature_and_test.md). Tests should encode intended hardware behavior, not calculate expected behavior from generated source.

This boundary cannot prove that QNX can discover the device or that the application API is wired correctly.

## 3. QNX integration verification

Use this boundary when changing:

- PCI attach or BAR mapping in the Resource Manager;
- backend selection and lifecycle execution;
- devctl handling and status normalization;
- `libvnpu`;
- QNX image contents or startup order;
- the stable client API and end-to-end operation flow.

Requirements:

- the QEMU hardware-behavior boundary is green;
- a QEMU build containing both devices;
- a locally installed and licensed QNX SDP 8.0.

Run:

```bash
QNX_SDP=../qnxsdp-8.0.6 \
QEMU=../qemu-8.2.2/build/qemu-system-x86_64 \
python3 tests/qnx/test_l3.py
```

Add `--print-markers` for the key guest lines or `--print-log` for the complete serial log.

The test:

1. generates both shipped chips;
2. cross-compiles two Resource Managers from the same core plus different generated backends;
3. builds chip-specific tests, the `h20_lite` cancel-recovery test, and one generic `vnpu-client` linked with `libvnpu.a`;
4. packs a QNX IFS;
5. boots `q35` QEMU with both PCI devices;
6. verifies the guest serial output.

The 12 checks prove:

- QNX sees PCI IDs `1234:8020` and `1234:8030`;
- `/dev/vnpu0` and `/dev/vnpu_mlp0` become ready;
- chip-specific guest tests pass (`TEST PASSED`, `MLP TEST PASSED`);
- the same generic client binary runs all four logical operations against both nodes;
- both nodes report `caps=0xf`, and combined backend IDs are distinct and correct;
- an unknown logical operation returns `ENOTSUP` before MMIO;
- `h20_lite` completes through the descriptor and one attached MSI vector (`H20 DESCRIPTOR MSI PASS`, `MSI vector=`), while `tiny_mlp` polls (`TINY POLL PASS`, `completion poll`);
- a cancelled in-flight `h20_lite` job — by the client timeout, a signal unblock, or client death — makes the Resource Manager run the backend reset and init recipes before the next device access, so no stale completion is attributed to a new job and the next ordinary submit succeeds (`vnpu-pci: RECOVERY PASS reason=...`, `H20 TIMEOUT RECOVERY PASS`, `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`, `H20 RECOVERY ALL PASS`);
- `probe` and `shutdown` each run once per device;
- guest contract IDs match generated manifests.

BAR sizing, MMIO widths, register holes, descriptor edge cases, and kernel edge cases belong to the QEMU hardware-behavior boundary and are intentionally not duplicated here.

Manual QNX image and boot instructions are in [`qnx/README.md`](qnx/README.md).

## Fast paths

Run the dependency-free host path:

```bash
scripts/run_demo.sh
```

Include QEMU hardware behavior:

```bash
scripts/run_demo.sh --l2
```

Run all available boundaries:

```bash
scripts/run_demo.sh --all
```

## Failure ownership

- A JSON path or cross-reference error belongs to input validation.
- A stale generated file or unexpected contract ID belongs to generator-contract verification.
- An incorrect MMIO value, SRAM result, or PCI response belongs to QEMU hardware behavior.
- A missing `/dev` node, failed lifecycle sequence, devctl error, or client mismatch belongs to QNX integration.
- If a lower boundary is red, fix or explain it before interpreting a higher-boundary result.

## Done criteria

Input and generator-contract verification is green when both generator test files pass (72 tests: 7 + 65) and `generate --check` reports current output for both shipped chips.

QEMU hardware-behavior verification is green when all 54 T-PCI, T-REG, T-MEM, T-OP, T-VAL, T-ASYNC, T-IRQ, and tiny_mlp cases pass with no skips.

QNX integration verification is green when all 12 guest checks pass and runtime combined IDs match both manifests.

## Repository hygiene

Run:

```bash
python3 scripts/check_public_repo.py
```

This checks publication hygiene such as required files, Markdown links, private paths, and committed binaries. It does not verify device behavior and is not a fourth behavior-test boundary.
