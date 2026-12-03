# Devpost submission text

Copy each section into the matching Devpost field.

Category: Developer Tooling & Host Tools.

Project status: created during the submission period (first commit 2026-11-26; development started in November 2026, after the 2026-11-02 start); no prior release.

## Project name

QNX-vNPU-Gen

## Tagline

Write a chip spec and a driver recipe; get a QEMU PCIe device and a QNX Resource Manager backend, and bring up QNX before the silicon exists.

## Links

- Repository: https://github.com/xiaotongyuan/devpost_qnx_2026 (license: GPL-2.0-or-later, `LICENSE` in the repository root)
- Demo video (under 3 minutes, public YouTube): https://www.youtube.com/watch?v=CD-K2z5xO6w
- Codelab: https://github.com/xiaotongyuan/devpost_qnx_2026/blob/main/tutorial/CODELAB.md
- Demo steps, from clone to the QNX guest log: `tutorial/DEMO.md`
- Chip authoring guide: `tutorial/AUTHORING.md`
- Recorded QNX guest logs: `submission/evidence/guest_log_markers.txt` and `submission/evidence/guest_log_full.txt`

The video opens with an animation of the workflow. Its final part is a recording of the QNX 8.0 guest running both chips.

## Inspiration

Driver bring-up for a new accelerator normally starts when silicon or an emulation platform arrives. Before that, the register map keeps changing, and every change is copied by hand into the virtual model, the QNX driver, and the tests. We wanted the register map and the programming steps to be data, owned by two teams, with everything downstream generated and traceable.

## What it does

QNX-vNPU-Gen is a host-side generator for pre-silicon QNX driver bring-up.

- You write two JSON files per chip. `spec.json` (hardware team): PCI IDs, BARs, registers, bits, opcodes. `recipe.json` (software team): `probe`, `reset`, `init`, `shutdown`, and operations, by register name only.
- `tools/gen_vchip.py` validates both and generates a QEMU PCIe device shell and a QNX driver backend, plus a manifest with three content-derived IDs.
- Each chip's compute behavior is a small handwritten QEMU model. The generator never touches it.
- One common QNX Resource Manager, one library (`libvnpu`), and one `vnpu-client` binary run unchanged on every generated chip.
- The two shipped chips differ in PCI IDs, registers, bit positions, opcodes, BAR2 size, and completion mode. `h20_lite` uses a BAR2 descriptor and one MSI vector. `tiny_mlp` uses MMIO operand registers and polling.
- The QNX 8.0 guest proves it: the same client passes all four operations on `/dev/vnpu0` and `/dev/vnpu_mlp0` (`caps=0xf`), and each driver prints a contract ID that matches the generator's manifest.

## Why QNX and who it is for

For QNX driver and platform teams adding an AI or NPU accelerator to automotive, medical, industrial, or robotics systems. Their driver work usually waits for stable RTL, FPGA, or silicon. This lets it start earlier, in the QNX structure it keeps later: a user-space Resource Manager that survives timed-out, signaled, or killed clients; MSI delivered as a pulse; PCI through `pci-server`; a custom IFS boot.

## Build and run

- QNX: QNX SDP 8.0 (tested with the SDP 8.0.6 tree layout), free for non-commercial use through QNX Everywhere. The SDP is not included.
- Target: QEMU 8.2.2 `qemu-system-x86_64`, `q35` machine, booting a custom QNX IFS. No physical hardware.
- Toolchain: `qcc -Vgcc_ntox86_64`, `ntox86_64-ar`, and `mkifs` from the SDP; Python 3.10+, `gcc`, and `ninja` on a Linux x86_64 host (tested on Ubuntu under WSL2).
- Steps: `scripts/setup_qemu.sh` builds QEMU 8.2.2 with both devices; `tutorial/DEMO.md` and `tutorial/CODELAB.md` give every command from clone to the guest log. `scripts/run_demo.sh` runs the host-only checks with just Python and `gcc`.

## How we built it

- A Python standard-library generator: schema and recipe validation, template expansion, ID computation. Output is deterministic; `generate --check` fails on stale files.
- Generated QEMU 8.2.2 PCI device shells (PCI/QOM, BAR0 registers, BAR2 SRAM, completion timer, MSI) with a plain-C hook ABI for the handwritten models.
- A chip-independent QNX Resource Manager and recipe interpreter that only executes resolved numeric steps.
- Three hand-written test layers: L1 generator (72 tests), L2 QEMU qtest without a guest (54 tests), L3 QNX guest (14 tests).

## Challenges

- Keeping the Resource Manager core truly chip-independent. Tests assert that the core and library contain no chip identity.
- Making recipes expressive enough for bring-up (bounded polls, read-and-compare probes, bit read-modify-write) without jumps, loops, or embedded C, so every recipe validates and every poll terminates.
- Safe signal-driven shutdown: the signal thread only sets a flag; MMIO runs once on the dispatch thread.

## Accomplishments we are proud of

- Two chips with different submission and completion modes, driven by one unchanged Resource Manager, library, and client binary in a real QNX 8.0 guest.
- MSI end to end: generated PCI capability and `QEMUTimer` in QEMU, `SIGEV_PULSE` and an asynchronous `devctl` reply in QNX.
- Cancel recovery in the guest: a timeout, a signal, or a killed client leads to `reset` and `init` before the next command (`H20 RECOVERY ALL PASS`).
- The contract ID printed by the guest equals the generator's manifest, and a test checks it.

## What we learned

- Splitting hardware facts from programming steps removes most duplicated editing in bring-up.
- Content-derived IDs make guest logs self-describing.
- Test layers should fail independently; using QNX tests to "prove" a QEMU model hides bugs.

## What's next

- Capability registers derived from the same values that configure the model.
- More programming models (richer tensor parameters, queues, host-memory DMA), each with its own contract and tests.
- More QNX versions and hosts, and CI that runs L1 and L2 on every change.

## Honest limits

Full list: the "Honest boundary" section of `README.md`.

- A software functional model: no RTL or silicon verification, no performance or timing model, no performance numbers.
- No DMA or NoC; one operation in flight; the CPU stages data into BAR2 SRAM.
- The guest runs four small INT8 kernels (NOP, dot product, RELU, 4x4 matmul) on both chips. It is not an AI inference stack.
- Tested only with QEMU 8.2.2 and QNX SDP 8.0 on x86_64. The SDP must be installed by the user.
- No users or adoption data.

## Built with

Python 3, C, QNX Neutrino 8.0 (Resource Manager, `devctl`, PCI server), QEMU 8.2.2 (QOM PCI device, qtest), JSON, Mermaid.

## Prize categories

### Developer Tooling & Host Tools (main category)

A host tool that removes hand-copying between a register map, a virtual device, a QNX driver, and tests. Two inputs, one CLI (`validate`, `generate`, `install-qemu`), `generate --check` for CI, and validation errors that name the JSON field. `scripts/run_demo.sh --all` runs validation, drift check, L1, L2, and L3; see `submission/JUDGING_GUIDE.md`.

### Best Codelab / Tutorial

https://github.com/xiaotongyuan/devpost_qnx_2026/blob/main/tutorial/CODELAB.md

A standalone path from clone to the QNX guest log, with the expected output after each step. Part A changes one recipe number and shows which contract IDs move. Part B changes a hardware opcode in `spec.json`, regenerates, rebuilds QEMU, and the unchanged QNX client still passes.

### Best Use of QNX-specific Technologies

Each mechanism runs in the QNX 8.0 guest and prints a line asserted by `tests/qnx/test_l3.py`.

| QNX mechanism | Where in the repository |
| --- | --- |
| Resource Manager + `devctl` | `qnx/driver/core/vnpu_resmgr.c` `main()`, `io_devctl()`; `qnx/lib/libvnpu.c` |
| `pci-server` attach, BAR mapping | `map_bars()`: `pci_device_attach`, `mmap_device_memory` |
| MSI via `InterruptAttachEvent` + `SIGEV_PULSE`, async reply | `arm_msi()`, `irq_pulse()`, `_RESMGR_NOREPLY` in `io_devctl()`, `MsgReply` in `reply_submit()` |
| Cancel recovery (timeout, signal, killed client) | `timer_pulse()`, `io_unblock()`, `io_close_ocb()`, `recover_device()`; `tests/qnx/vnpu_recovery_test.c` |
| Signal-driven shutdown | `stop_thread()` (`sigwait`, `MsgSendPulse`), `shutdown_once()` |
| Custom IFS boot | `qnx/image/qnx800_pci.build`; `mkifs` in `build_ifs()` in `tests/qnx/test_l3.py` |

The README's "QNX evidence map" adds the guest-log line for each row.
