# VNPU_H20_LITE: features and tests

A feature describes what the hardware **is**, what it connects to, and what it does on an illegal access. A test describes how software **proves** that feature. How to run each layer, where the tests live, and what they need: see `tests/PLAN.md`.

This document specifies the `h20_lite` chip (spec schema 3.0: BAR2 descriptor submission, asynchronous execution, MSI completion). The QEMU device is a generated shell (`qemu/device/generated/vnpu_h20_lite.c`, PCI/BAR0/reset/BAR2/timer/MSI) plus a handwritten model (`qemu/device/models/h20_lite/vnpu_h20_lite_model.c`, descriptor snapshot/decode/validation and the kernels); the L2 tests observe the two together. `tiny_mlp` (spec schema 2.0: MMIO operand registers, polled completion) is covered by the heterogeneous L2 and L3 tests (`tests/vchip/test_tiny_mlp.py`, `tests/qnx/`).

Three layers:

| Layer | Prefix | Directory | Guest OS |
| --- | --- | --- | --- |
| L1 generator | T-GEN-* | `tests/generator/` | none |
| L2 vchip / qtest | T-PCI T-REG T-MEM T-OP T-VAL T-ASYNC T-IRQ | `tests/vchip/` | none, QEMU only |
| L3 QNX | T-QNX-* | `tests/qnx/` | QNX IFS |

Shipped test counts: L1 72 (7 + 65), L2 54 (45 `h20_lite` + 9 `tiny_mlp`), L3 14 (12 guest tests + 2 marker and path tests).

Every feature must list at least one test. A LATER feature still needs a test ID; the test may skip until the feature exists, but the mapping must not be missing.

Bus-level failures (bad address, bad width, misaligned access, timeout) -> reads return `0xFFFFFFFF` (0xFF replicated to the access width) and writes are ignored.
Functional failures (bad descriptor location or header, unknown opcode, operand out of range or overlapping) -> the MMIO access succeeds, no result is written, and completion sets `REG_STATUS.DONE|ERR` and latches `REG_IRQ_STATUS.IRQ_ERR`.

Terms: byte = 8, halfword = 16, word/dword = 32, qword = 64 bits. Registers are addressed in 32-bit words. PCIe has no bit transactions.

---

## 1. Feature catalog

### 1.1 Configuration space and BARs (F-PCI-*)

After reset the low bits of a BAR slot hold the type; during enumeration the high bits are written with the base address. A 64-bit BAR uses two consecutive slots.

#### F-PCI-01 Device identity

Config space `Vendor ID = 0x1234`, `Device ID = 0x8020`, `Revision ID = 0x01`. A fixed Class Code is sufficient.

Tests: L1 `T-GEN-03`; L2 `T-PCI-01`; L3 `T-QNX-01`

#### F-PCI-02 Memory Space Enable

With `Command[1]=0`, BAR0/BAR2 are invisible to software. After enumeration it is 1. There is no I/O BAR, so `Command[0]=0`.

Tests: L2 `T-PCI-05`; L3 `T-QNX-02` (being able to map MMIO implies MSE is on)

#### F-PCI-03 BAR0: 32-bit, non-prefetchable, MMIO, 4 KiB

Memory BAR, bit2:1=00, occupies BAR0 only. Prefetchable=0. Writing all ones and reading back yields zeros in the low 12 bits. The contents are the register file; `0x10`-`0x20` and `0x34`-`0xFFF` are error addresses.

Tests: L1 `T-GEN-03` (size macro); L2 `T-PCI-02`, `T-PCI-06`

#### F-PCI-04 BAR2: 64-bit, prefetchable, MMIO, 64 MiB

Memory BAR, bit2:1=10, occupies BAR2+BAR3. Prefetchable=1. SRAM; reads have no side effects. "64-bit" refers to the base address encoding, not to every data access. The top 4 KiB (`0x3FFF000`-`0x3FFFFFF`) is the descriptor window; see F-MEM-05.

Tests: L1 `T-GEN-03`; L2 `T-PCI-03`, `T-PCI-06`

#### F-PCI-05 Unimplemented BAR slots

BAR1, BAR4, BAR5, and the expansion ROM read 0.

Tests: L2 `T-PCI-04`

#### F-PCI-06 Bus Master Enable gates MSI

The device never DMAs: it touches no host memory except the MSI message write. `Command[2]` (BME) gates that write: with BME=0 the operation still completes and `IRQ_STATUS` still latches, but no MSI is delivered.

Tests: L2 `T-PCI-07`

#### F-PCI-07 Timeout / no completer

Host bridge master abort: reads return `0xFFFFFFFF`. The QEMU user-space device does not count timeouts; the observable result is the same as for a bad address.

Tests: L2 `T-PCI-08` (same all-ones read as a bad address; no real timeout injection)

#### F-PCI-08 MSI capability: one vector

A capability-list entry, not a BAR bit. One vector (QMASK=0), 64-bit address capable, disabled after reset. Delivery additionally requires `CTRL_IRQ_EN=1`; see F-IRQ-02.

Tests: L2 `T-PCI-09`, `T-IRQ-02`; L3 `T-QNX-09` (`MSI vector=` attached in the guest)

---

### 1.2 BAR0 access rules (F-REG-*)

#### F-REG-01 Architectural access

Defined registers: 32-bit, 4-byte aligned, little-endian. This is the only legal access for a driver.

Tests: L1 `T-GEN-04`; L2 `T-REG-02`; L3 `T-QNX-03` (legal 32-bit programming path)

#### F-REG-02 Non-32-bit access

Byte / halfword / qword: reads return all ones, writes are ignored, `STAT_ERR` is not set. No partial register update.

Tests: L2 `T-REG-07` `T-REG-08` `T-REG-09`

#### F-REG-03 Misaligned 32-bit access

Offset not a multiple of 4: same as F-REG-02.

Tests: L2 `T-REG-10`

#### F-REG-04 No byte strobes

Changing one bit requires a 32-bit read-modify-write. Writing only `0x1` clears other bits that were set.

Tests: L2 `T-REG-03`

#### F-REG-05 Writes to RO registers

32-bit writes to DEV_ID, ARCH_INFO, STATUS, and EXEC_CYCLES are ignored and the value read back is unchanged. `STAT_ERR` is not set.

Tests: L2 `T-REG-05`

#### F-REG-06 Reserved bits

Undefined bits of RW registers are RAZ/WI. `REG_CTRL[31:3]` reads 0 after writing 1. START and RESET are edge-triggered commands: CTRL reads back only the IRQ_EN bit.

Tests: L2 `T-REG-03` `T-REG-04`

#### F-REG-07 Unimplemented BAR0 offsets (error addresses)

`0x10`-`0x20` and `0x34 <= offset < 0x1000`: 32-bit reads return `0xFFFFFFFF`, writes are ignored.

Tests: L2 `T-REG-06`, `T-PCI-08`

#### F-REG-08 Reset values

Cold start and `CTRL_RESET=1`: registers return to the spec `default`. SRAM is not cleared by `CTRL_RESET`. `CTRL_RESET` reads back 0.

Tests: L1 `T-GEN-04` (`_DEF` macros); L2 `T-REG-01` `T-REG-11`

#### F-REG-09 Register semantics

| Offset | Name | Access | Reset | Semantics |
| --- | --- | --- | --- | --- |
| 0x00 | REG_DEV_ID | RO | 0x20260820 | Chip ID |
| 0x04 | REG_ARCH_INFO | RO | 0x010005DC | [31:16]=256 MACs, [15:0]=1500 MHz |
| 0x08 | REG_CTRL | RW | 0 | bit0 START, bit1 RESET, bit2 IRQ_EN |
| 0x0C | REG_STATUS | RO | 0 | bit0 BUSY, bit1 DONE, bit2 ERR |
| 0x24 | REG_EXEC_CYCLES | RO | 0 | simulated duration |
| 0x28 | REG_DESC_OFF | RW | 0 | BAR2 offset of the descriptor latched on START |
| 0x2C | REG_IRQ_STATUS | RW1C | 0 | bit0 IRQ_DONE, bit1 IRQ_ERR (write 1 to clear) |
| 0x30 | REG_DESC_LEN | RW | 0 | descriptor length in bytes (must be 32) |

`START`: a CTRL write with bit0 set starts the operation while BUSY=0. A START while BUSY is ignored and does not clear IRQ_EN.

Tests: L1 `T-GEN-04` `T-GEN-05`; L2 `T-REG-01` `T-REG-02`; L3 `T-QNX-03`

---

### 1.3 BAR2 storage (F-MEM-*)

#### F-MEM-01 Access widths

Naturally aligned byte/halfword/word/qword. QEMU may split misaligned accesses. No side effects.

Tests: L2 `T-MEM-01`

#### F-MEM-02 Bounds

`0 <= off` and `off+size <= 64 MiB`. An access outside the window never reaches the device callback.

Tests: L2 `T-MEM-02` `T-MEM-03`

#### F-MEM-03 Reset

SRAM is 0 at power-up and after a system reset. `CTRL_RESET` does not clear SRAM.

Tests: L2 `T-REG-11` `T-MEM-05` `T-ASYNC-04`

#### F-MEM-04 Isolation from BAR0

Writing BAR2 does not change registers; writing BAR0 does not change SRAM (except through a started operation).

Tests: L2 `T-MEM-04`

#### F-MEM-05 Reserved descriptor window

The top 4 KiB of BAR2 (`0x3FFF000`-`0x3FFFFFF`) is reserved for descriptors. Descriptors must live entirely inside it; tensor operands must lie entirely below it. The Resource Manager rejects client SRAM reads/writes that overlap the window.

Tests: L2 `T-OP-07`, `T-VAL-01`, `T-VAL-03`; L3 `T-QNX-09` (`H20 RESERVED REJECT PASS`)

---

### 1.4 Submission, execution, and completion (F-DESC-*, F-OP-*, F-ASYNC-*, F-IRQ-*)

#### F-DESC-01 Descriptor format and placement

One fixed 32-byte little-endian descriptor in the reserved window: `magic` (0x56444553) @0, `version` (1) @4 u16, `size` (32) @6 u16, `opcode` @8, `src_a` @12, `src_b` @16, `dst` @20, `len` @24, `flags` @28. The driver (CPU PIO) writes it into BAR2, sets DESC_OFF/DESC_LEN, then START. The descriptor is a parameter block, not microcode or a kernel binary; BAR2 PIO is not DMA.

Tests: L2 `T-REG-02`, `T-OP-02`; L3 `T-QNX-09` (`desc_off=0x3fff000 desc_len=32`)

#### F-DESC-02 Descriptor validation

On START the handwritten model latches a snapshot of the 32 bytes through the bounded BAR2 span. DESC_LEN must be 32 and DESC_OFF must satisfy `0x3FFF000 <= off <= 64 MiB - 32`. The snapshot must carry the exact magic, version, size, and a known opcode. Any violation: no kernel runs, no SRAM is written, DONE|ERR and IRQ_ERR are set.

Tests: L2 `T-VAL-01` `T-VAL-02` `T-ASYNC-02`

#### F-OP-01 Idle

After reset BUSY=0, DONE=0, ERR=0, IRQ_STATUS=0.

Tests: L2 `T-OP-00` (read STATUS==0, together with T-REG-01)

#### F-OP-02 Asynchronous start and completion

A legal START sets BUSY=1 and arms a `QEMUTimer` (`exec-delay-ns`, default 100000 ns, a device property). While BUSY, START is ignored and DST is not yet written. When the timer fires, the generated shell calls the model's `on_complete`; the model validates the descriptor snapshot and runs the kernel, then `finish` writes EXEC_CYCLES, sets DONE (and ERR on failure), latches IRQ_STATUS, and notifies MSI if enabled. The next successful START clears DONE/ERR first. `exec-delay-ns` is a constant timer, not a timing model.

Tests: L2 `T-ASYNC-01` `T-ASYNC-05` `T-OP-08`; L3 `T-QNX-03`

#### F-OP-03 OP_INT8_DOT_PRODUCT

`opcode=0x01`. `sum int8(A[i])*int8(B[i])` is written as a little-endian int32 at DST. `N=0` yields 0 with ERR=0.

Tests: L1 `T-GEN-05` (opcode macro); L2 `T-OP-02` `T-OP-03` `T-OP-04`; L3 `T-QNX-03`

#### F-OP-04 OP_NOP

`0x00`: does not touch SRAM, DONE=1, ERR=0, EXEC_CYCLES=1.

Tests: L2 `T-OP-01`

#### F-OP-05 OP_RELU / OP_MATMUL_4X4

`0x02`: `dst[i] = max(0, int8(src_a[i]))` for N bytes. `0x03`: signed int8 4x4 matrix product, 16 bytes per operand, result truncated to int8. Both are real kernels in the handwritten models of `h20_lite` and `tiny_mlp`; the generator emits no kernel code.

Tests: L2 `T-OP-05` `T-OP-06` (plus `T-OP-MLP-01/02` on tiny_mlp); L3 `T-QNX-06`, `T-QNX-07`

#### F-OP-ERR Functional errors

Unknown opcode, A/B/DST reaching the reserved window or beyond 64 MiB, or pairwise (including self-) overlap of the operand ranges: no result is written, SRAM is untouched, DONE=1, ERR=1, IRQ_ERR latched.

Tests: L2 `T-VAL-02` `T-VAL-03` `T-VAL-04`

#### F-IRQ-01 IRQ cause and RW1C acknowledge

Completion latches IRQ_DONE on success or IRQ_ERR on failure; bits accumulate until cleared. REG_IRQ_STATUS is write-1-to-clear: writing 1 to an unset bit does not set it, writing 0 clears nothing, and bits clear independently.

Tests: L2 `T-IRQ-01`; L3 `T-QNX-09` (`irq_status=0x0` after the RM acknowledges)

#### F-IRQ-02 MSI delivery gating

Vector 0 is notified on completion only when CTRL_IRQ_EN=1, the PCI MSI capability is enabled, and BME=1. IRQ_STATUS latches regardless, so polling IRQ_STATUS always works.

Tests: L2 `T-IRQ-02` `T-PCI-07`; L3 `T-QNX-09`

#### F-ASYNC-01 In-flight reset

`CTRL_RESET` while BUSY cancels the pending timer, resets registers, and keeps SRAM; a system reset cancels the timer and zeroes SRAM. The canceled timer never fires, so no late DONE/IRQ/MSI appears.

Tests: L2 `T-ASYNC-03` `T-ASYNC-04`

---

## 2. Test steps (by layer)

Steps do not redefine the hardware.

### 2.1 L1 `tests/generator/` — T-GEN-*

```bash
cd qnx-vnpu-gen && python3 tests/generator/test_headers.py
```

| ID | Step | Expected | Feature |
| --- | --- | --- | --- |
| T-GEN-01 | Run `gen_vchip.py` on `h20_lite/spec.json` | The canonical shell and `vnpu_h20_lite_hw_defs.h` exist; `chips/h20_lite/generated/` holds only `manifest.json`; no `hw_defs.h` / `drv_defs.h` in `chips/h20_lite/generated/` or `qemu/device/`; exit 0 | generator itself |
| T-GEN-02 | List `qemu/device/generated/*.h`; parse every `#define` | Exactly one header per chip; macro names and values parse | single source of truth |
| T-GEN-03 | Compare against spec.pcie | VID/DID/REV and BAR0_SIZE macros match | F-PCI-01/03/04 |
| T-GEN-04 | Compare against spec.registers | Every `REG_*` offset and `_DEF` match | F-REG-08/09 |
| T-GEN-05 | Compare against opcodes and bitfields | Every OP_*, CTRL_*, STAT_* match | F-REG-09, F-OP-03 |
| T-GEN-06 | Compare each chip's `vnpu_<chip>_hw_defs.h` against `golden/<chip>/` with live spec opcodes overlaid | Formatting matches the golden; `OP_*` values follow the current spec; each golden directory holds only that one header | golden header contract |
| T-GEN-07 | Generate `qemu/device/generated/vnpu_h20_lite.c` | A shell: `vnpu-pci`, BAR0/BAR2 registration, MSI, timer, model registration/`bar2_span`/`schedule_complete`/`finish`, per-register hooks; no kernel code and no descriptor decode; no legacy `qemu/device/vnpu_pci.c` | generated shell |
| T-GEN-08..19 | `validate --spec` on invalid JSON / missing role / wrong kernel | Exit 1, error points at the field | Schema 2.0/3.0 |
| T-GEN-20..23 | Generator walks registers and delegates compute to the model; `tiny_mlp` has its own shell and TypeInfo; backend is data, core is shared | No `@@CHIP@@`; no kernel code in either shell; no chip identity in core | single source of truth, shell/model split |

`tests/generator/test_schema.py` covers validation from T-GEN-08 onward, schema 3.0 submission/completion validation, recipe schema 2.0 actions (`write_descriptor`, `wait_irq`), descriptor layout ABI, two-chip generation, contract IDs, recipe step-order rules (exactly one `read_result status` after completion, `write_descriptor`→START→`wait_irq`, `wait_irq` must name every IRQ bit), and the resource manager's recovery/dispatch contract. Further tests pin the shell/model split (no `tools/kernels.py`, no compute in the generator, generation leaves `qemu/device/models/` untouched) and `install-qemu` (generated shells plus model C files, basename conflicts rejected). `test_schema.py` has 65 tests and `test_headers.py` 7, so L1 is 72. The T-GEN-06 number is reserved for the golden-header comparison in `test_headers.py` (formatting from `golden/<chip>/`, `OP_*` values from the live spec); it no longer denotes invalid JSON.

### 2.2 L2 `tests/vchip/` — no guest

qtest enumerates, programs BARs, and enables MSE itself. Read registers out of order, not in increasing offset order.

| ID | Step | Expected | Feature |
| --- | --- | --- | --- |
| T-PCI-01 | Read config-space VID/DID/RID | 0x1234 / 0x8020 / 0x01 | F-PCI-01 |
| T-PCI-02 | Write `0xFFFFFFFF` to BAR0, read back | Memory, 32-bit, non-prefetch, 4 KiB | F-PCI-03 |
| T-PCI-03 | Same sizing on BAR2/BAR3 | Memory, 64-bit, prefetch, 64 MiB | F-PCI-04 |
| T-PCI-04 | Read BAR1/4/5, ROM | 0 | F-PCI-05 |
| T-PCI-05 | One MMIO read of DEV_ID before and after enabling MSE | All ones or invisible before; 0x20260820 after | F-PCI-02 |
| T-PCI-06 | Program BAR bases | Non-zero, aligned to size | F-PCI-03/04 |
| T-PCI-07 | Submit with MSI configured but BME=0, then with BME=1 | No MSI write, then MSI write | F-PCI-06, F-IRQ-02 |
| T-PCI-08 | 32-bit read of an unimplemented offset | `0xFFFFFFFF` | F-PCI-07, F-REG-07 |
| T-PCI-09 | Read MSI capability | Present, 1 vector, 64-bit, disabled after reset | F-PCI-08 |
| T-REG-01 | After reset, read 0x00..0x30 out of order | Equal to each `default` | F-REG-08/09, F-OP-01 |
| T-REG-02 | 32-bit writes to DESC_OFF, DESC_LEN | Read back the same | F-REG-01/09, F-DESC-01 |
| T-REG-03 | Write IRQ_EN to CTRL | Reads back IRQ_EN, not started | F-REG-04/06 |
| T-REG-04 | Write `0xFFFFFFF8` to CTRL | Reads back 0 | F-REG-06 |
| T-REG-05 | Write DEV_ID=0, STATUS=7 | Reads still show the reset values | F-REG-05 |
| T-REG-06 | Read/write 0x10, 0x34, 0x100, 0xFFC | Reads all ones | F-REG-07 |
| T-REG-07 | 8-bit read of DEV_ID; 8-bit write of 0x01 to CTRL | Read 0xFF; CTRL still 0 | F-REG-02 |
| T-REG-08 | 16-bit write of 0x0001 to CTRL | CTRL=0 | F-REG-02 |
| T-REG-09 | 64-bit read at 0x00 | All ones, not two concatenated registers | F-REG-02 |
| T-REG-10 | 32-bit read at offset 0x02 | `0xFFFFFFFF` | F-REG-03 |
| T-REG-11 | Change RW registers and write 0xA5 to BAR2[0], then RESET | Registers at default; BAR2[0] still 0xA5 | F-REG-08, F-MEM-03 |
| T-MEM-01 | Write a pattern to BAR2[0] with 1/2/4/8-byte accesses, read back | Identical | F-MEM-01 |
| T-MEM-02 | qword write at `64MiB-8` | Succeeds | F-MEM-02 |
| T-MEM-03 | Access outside the mapped window | Device STATUS unchanged | F-MEM-02 |
| T-MEM-04 | Change SRAM, read every defined BAR0 register | Registers unchanged | F-MEM-04 |
| T-MEM-05 | Read BAR2[0] and the reserved window after power-up | 0 | F-MEM-03 |
| T-OP-00 | STATUS and IRQ_STATUS after reset | 0 | F-OP-01 |
| T-OP-01 | NOP descriptor, START | DONE=1 ERR=0, IRQ_DONE latched, SRAM unchanged, cycles=1 | F-OP-04 |
| T-OP-02 | N=4 A=[1,2,3,4] B=[1,1,1,1] | DST=10, DONE=1 ERR=0, cycles=4 | F-OP-03 |
| T-OP-03 | LEN=0 | DST four bytes of 0, ERR=0 | F-OP-03 |
| T-OP-04 | A=[-1] B=[2] | DST=-2 | F-OP-03 |
| T-OP-05 | RELU on signed bytes | `max(0, x)` per byte, cycles=N | F-OP-05 |
| T-OP-06 | MATMUL_4X4 signed | int8-truncated 4x4 product, cycles=16 | F-OP-05 |
| T-OP-07 | Descriptor in the last 32-byte slot of the reserved window | Runs normally | F-MEM-05, F-DESC-01 |
| T-OP-08 | NOP then DOT back to back | Second START clears DONE/ERR first; result correct | F-OP-02 |
| T-VAL-01 | DESC_OFF outside the window / DESC_LEN != 32 | DONE\|ERR, IRQ_ERR, SRAM clean | F-DESC-02 |
| T-VAL-02 | Bad magic / version / size / unknown opcode | DONE\|ERR, IRQ_ERR, SRAM clean | F-DESC-02, F-OP-ERR |
| T-VAL-03 | Operands reaching the reserved window or past BAR2 | DONE\|ERR, descriptor bytes intact | F-MEM-05, F-OP-ERR |
| T-VAL-04 | Partial and self overlap of operand ranges | DONE\|ERR, no SRAM byte modified | F-OP-ERR |
| T-ASYNC-01 | Poll during flight; START again while BUSY | BUSY visible; second START ignored, IRQ_EN kept | F-OP-02, F-REG-09 |
| T-ASYNC-02 | Clobber the BAR2 descriptor and DESC_OFF/LEN mid-flight | Execution uses the snapshot and succeeds | F-DESC-02, F-OP-02 |
| T-ASYNC-03 | CTRL_RESET while BUSY | Timer canceled, regs reset, SRAM kept, no late IRQ/MSI | F-ASYNC-01 |
| T-ASYNC-04 | System reset while BUSY | Timer canceled, SRAM zeroed, no late IRQ/MSI | F-ASYNC-01, F-MEM-03 |
| T-ASYNC-05 | `-device vnpu-pci,exec-delay-ns=500000` | DONE only after the custom delay | F-OP-02 |
| T-IRQ-01 | RW1C sequences on IRQ_STATUS | Bits latch, accumulate, clear independently | F-IRQ-01 |
| T-IRQ-02 | Toggle CTRL_IRQ_EN / MSI enable / BME across submissions | MSI delivered only when all three allow | F-IRQ-02 |

T-PCI-02/03 scramble the BAR bases; they are restored afterwards. The `tiny_mlp` suite (`T-PCI-MLP-*`, `T-REG-MLP-*`, `T-OP-MLP-*`, 9 cases) pins the early-stage doorbell-plus-poll contract: shuffled offsets, shifted bits, 4 MiB BAR2, and the same four kernels.

### 2.3 L3 `tests/qnx/` — QNX IFS

| ID | Step | Expected | Feature |
| --- | --- | --- | --- |
| T-QNX-01 | `pci-tool` | Shows 1234:8020 | F-PCI-01 |
| T-QNX-02 | Resource manager attaches and maps BAR0/BAR2 | `/dev/vnpu0` usable | F-PCI-02/03/04 |
| T-QNX-03 | Run the T-OP-02 vector through `SUBMIT_OP` | Prints `TEST PASSED` | F-REG-01/09, F-OP-02/03 |
| T-QNX-04 | `pci-tool` | Shows 1234:8030 | tiny_mlp identity |
| T-QNX-05 | `tiny_mlp` resource manager attaches | `/dev/vnpu_mlp0` usable | two device nodes |
| T-QNX-06 | `SUBMIT_OP` INT8_DOT + RELU + NOP + MATMUL | Prints `MLP TEST PASSED` | shifted offsets/bitfields/ops |
| T-QNX-07 | Same `vnpu-client` binary on both nodes | `VNPU CLIENT PASS` twice, all four ops each | common library and core |
| T-QNX-08 | Read caps / combined backend IDs | Caps `0xf` / `0xf`, at least two distinct IDs | contract identity |
| T-QNX-09 | Unknown logical op 99; descriptor/MSI state; completion modes | `UNSUPPORTED ENOTSUP NO-MMIO PASS`; `H20 DESCRIPTOR MSI PASS`; `MSI vector=`; `TINY POLL PASS`; `completion poll` | logical-op gating, F-DESC-01, F-IRQ-01/02 |
| T-QNX-10 | `SIGTERM` to both resource managers after the clients | One `PROBE PASS` before and one `SHUTDOWN PASS` after, per device | lifecycle recipes |
| T-QNX-11 | Compare guest contract IDs with `chips/*/generated/manifest.json` | Both combined IDs appear in the guest log | generator / guest agreement |
| T-QNX-12 | H20 cancel recovery: with IRQ_EN cleared through raw MMIO, a submit is cancelled by the 1 s timeout, by a signal, and by client death | `H20 TIMEOUT/UNBLOCK/CLIENT-DEATH RECOVERY PASS`, driver `RECOVERY PASS reason=...`, no `RECOVERY FAIL`; the next submit succeeds with IRQ_EN restored and IRQ_STATUS clean | quiesce (reset+init) before the next job |

---

## 3. Feature -> test map (no missing rows)

| Feature | L1 | L2 | L3 |
| --- | --- | --- | --- |
| F-PCI-01 | T-GEN-03 | T-PCI-01 | T-QNX-01 |
| F-PCI-02 | — | T-PCI-05 | T-QNX-02 |
| F-PCI-03 | T-GEN-03 | T-PCI-02, T-PCI-06 | T-QNX-02 |
| F-PCI-04 | T-GEN-03 | T-PCI-03, T-PCI-06 | T-QNX-02 |
| F-PCI-05 | — | T-PCI-04 | — |
| F-PCI-06 | — | T-PCI-07 | — |
| F-PCI-07 | — | T-PCI-08 | — |
| F-PCI-08 | — | T-PCI-09, T-IRQ-02 | T-QNX-09 |
| F-REG-01 | T-GEN-04 | T-REG-02 | T-QNX-03 |
| F-REG-02 | — | T-REG-07/08/09 | — |
| F-REG-03 | — | T-REG-10 | — |
| F-REG-04 | — | T-REG-03 | — |
| F-REG-05 | — | T-REG-05 | — |
| F-REG-06 | — | T-REG-03/04 | — |
| F-REG-07 | — | T-REG-06, T-PCI-08 | — |
| F-REG-08 | T-GEN-04 | T-REG-01/11 | — |
| F-REG-09 | T-GEN-04/05 | T-REG-01/02, T-ASYNC-01 | T-QNX-03 |
| F-MEM-01 | — | T-MEM-01 | — |
| F-MEM-02 | — | T-MEM-02/03 | — |
| F-MEM-03 | — | T-REG-11, T-MEM-05, T-ASYNC-04 | — |
| F-MEM-04 | — | T-MEM-04 | — |
| F-MEM-05 | — | T-OP-07, T-VAL-01/03 | T-QNX-09 |
| F-DESC-01 | T-GEN-05 | T-REG-02, T-OP-02/07 | T-QNX-09 |
| F-DESC-02 | — | T-VAL-01/02, T-ASYNC-02 | — |
| F-OP-01 | — | T-OP-00 | — |
| F-OP-02 | — | T-ASYNC-01/05, T-OP-08 | T-QNX-03 |
| F-OP-03 | T-GEN-05 | T-OP-02/03/04 | T-QNX-03 |
| F-OP-04 | T-GEN-05 | T-OP-01 | — |
| F-OP-05 | T-GEN-05 | T-OP-05/06 | T-QNX-06/07 |
| F-OP-ERR | — | T-VAL-02/03/04 | — |
| F-IRQ-01 | — | T-IRQ-01 | T-QNX-09 |
| F-IRQ-02 | — | T-IRQ-02, T-PCI-07 | T-QNX-09 |
| F-ASYNC-01 | — | T-ASYNC-03/04 | — |

A "—" means that layer does not test the feature (the generator executes no MMIO; the QNX layer does not repeat bus-protocol checks). It is not a missing test: L1 or L2 covers it.

---

## 4. Illegal operations (implementation reference)

| Software action | Read data | Write | STATUS.ERR |
| --- | --- | --- | --- |
| Wrong width / misaligned | all ones | ignored | unchanged |
| Unimplemented BAR0 offset | `0xFFFFFFFF` | ignored | unchanged |
| Timeout | `0xFFFFFFFF` | — | unchanged |
| Write to RO | true register value | ignored | unchanged |
| Write to reserved bits | those bits read 0 | those bits ignored | unchanged |
| Write 1 to an unset IRQ_STATUS bit | bit stays 0 | RW1C, no set | unchanged |
| Outside the mapped window | usually all ones | — | unchanged |
| Bad DESC_OFF/DESC_LEN, bad descriptor header, unknown opcode, operand out of range or overlapping | normal STATUS | result not written, SRAM untouched | DONE+ERR set, IRQ_ERR latched |
| START while BUSY | normal | second START ignored | unchanged |
