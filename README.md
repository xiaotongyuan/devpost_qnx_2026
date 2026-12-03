# QNX-vNPU-Gen

**Two JSON files per chip become a QEMU PCIe accelerator device and a QNX driver backend, so QNX driver work can start before the silicon exists.**

How it works:

1. The hardware team writes `spec.json` (PCI IDs, BARs, registers, bits, opcodes). The software team writes `recipe.json` (lifecycle and operation steps, by register name).
2. `tools/gen_vchip.py` validates both and generates a QEMU PCIe device shell and a QNX backend.
3. One handwritten QNX Resource Manager, one library (`libvnpu`), and one client binary run unchanged on both shipped chips.

Demo video: https://www.youtube.com/watch?v=CD-K2z5xO6w

Start here:

- Judges: [`submission/JUDGING_GUIDE.md`](submission/JUDGING_GUIDE.md), the shortest verification route.
- Hands-on: [`tutorial/CODELAB.md`](tutorial/CODELAB.md), from clone to the QNX guest log, then change a chip and watch.
- Quick check without QEMU or QNX: `scripts/run_demo.sh` (Python 3.10+ and `gcc` only).

## Build and run at a glance

| Item | Value |
| --- | --- |
| QNX version | QNX SDP 8.0 (QNX Neutrino 8.0), tested with the SDP 8.0.6 tree layout; default path `../qnxsdp-8.0.6` |
| Target | QEMU 8.2.2 `qemu-system-x86_64`, `q35` machine, booting a custom QNX IFS; no physical hardware |
| Toolchain | from the SDP: `qcc -Vgcc_ntox86_64`, `ntox86_64-ar`, `mkifs`; on the host: Python 3.10+, `gcc`, `ninja` |
| Host | Linux x86_64; tested on Ubuntu under WSL2; native Windows and macOS not tested |
| Getting the tools | QNX SDP 8.0 is free for non-commercial use through [QNX Everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere); QEMU 8.2.2 source is [qemu-8.2.2.tar.xz](https://download.qemu.org/qemu-8.2.2.tar.xz) |
| Quick path | [`scripts/setup_qemu.sh`](scripts/setup_qemu.sh) downloads QEMU 8.2.2 and builds it with both vNPU devices; [`tutorial/DEMO.md`](tutorial/DEMO.md) has every step through the QNX guest log |

Override the default paths with `QEMU` and `QNX_SDP`. QNX SDP, QEMU source, IFS images, and cross-compiled binaries are not in this repository.

## Why QNX

AI accelerators now ship in the systems QNX runs: automotive SoCs, and medical, industrial, and robotics edge devices. The QNX driver is on the critical path, but it usually waits for stable RTL, FPGA, or silicon while the register map keeps changing. This project lets the driver start against an executable model of that register map and follow its changes. The driver already uses the QNX structure it keeps after silicon:

- **User-space Resource Manager.** `/dev/vnpu0` is served by an ordinary process. A client that times out, is signaled, or is killed does not take down the driver; it resets the device and the next command works.
- **Interrupts as messages.** MSI completion arrives as a `SIGEV_PULSE` through `InterruptAttachEvent`, and the blocked `devctl` is answered with `MsgReply`.
- **PCI through `pci-server`, boot through a custom `mkifs` buildfile.**

No latency, jitter, or determinism was measured. The guest runs in QEMU.

## How it fits together

```mermaid
flowchart LR
    Spec["spec.json<br/>HW register contract"] --> Gen["gen_vchip.py<br/>validate and generate"]
    Recipe["recipe.json<br/>SW programming recipe"] --> Gen
    Gen --> SwGen["generated QNX backend + devctl header"]
    Core["handwritten<br/>Resource Manager core + libvnpu"] --> Software["QNX driver + application API"]
    SwGen --> Software
    Gen --> HwGen["generated QEMU device shell + header"]
    Model["handwritten<br/>behavioral model"] --> Device["QEMU vNPU"]
    HwGen --> Device
```

```mermaid
flowchart LR
    App["QNX application"] --> Lib["libvnpu<br/>stable logical API"]
    Lib -->|"devctl"| ResMgr["QNX Resource Manager<br/>common core + generated backend"]
    ResMgr -->|"PCI MMIO"| Device["QEMU vNPU<br/>generated shell + handwritten model"]
    Device -.->|"same register contract later"| Hardware["RTL emulator, FPGA, or silicon"]
```

At startup the Resource Manager attaches the PCI function, maps its BARs, and runs the `probe`, `reset`, and `init` recipes. An application stages data in BAR2 SRAM and submits a logical operation through `libvnpu`. The generated backend turns it into resolved MMIO steps. The chip's handwritten QEMU model runs the kernel, and the driver learns of completion by polling or by one MSI vector, as the chip's spec declares.

The generator writes only the device shell and the backend. Each chip's compute behavior is a handwritten QEMU model that the generator never touches. Only edits to `spec.json` or `recipe.json` need regeneration.

## The two chips

| | `h20_lite` (late-stage contract) | `tiny_mlp` (early-stage contract) |
| --- | --- | --- |
| Schemas | spec 3.0, recipe 2.0 | spec 2.0, recipe 1.1 |
| PCI ID / QNX node | `1234:8020`, `/dev/vnpu0` | `1234:8030`, `/dev/vnpu_mlp0` |
| BAR2 | 64 MiB | 4 MiB |
| Submission | fixed 32-byte descriptor in the top 4 KiB of BAR2 | operands in BAR0 MMIO registers |
| Completion | one MSI vector, asynchronous `QEMUTimer` | status polling, synchronous |

They also differ in register offsets, control and status bit positions, and opcodes. Both run the same four logical operations (`NOP`, `INT8_DOT`, `RELU`, `MATMUL_4X4`) and report `caps=0xf`. The names are illustrative labels for a hypothetical accelerator, not any vendor's product.

## QNX evidence map

The right-hand column is printed in the QNX 8.0 guest and asserted by [`tests/qnx/test_l3.py`](tests/qnx/test_l3.py). All driver symbols are in `qnx/driver/core/vnpu_resmgr.c` unless another file is named.

| QNX feature | File and symbol | Guest-log line |
| --- | --- | --- |
| Resource Manager | `main()`: `dispatch_create`, `iofunc_func_init`, `iofunc_attr_init`, `resmgr_attach`, `dispatch_block` / `dispatch_handler` loop | `vnpu-pci: /dev/vnpu0 ready contract=...`, `vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=...` |
| `devctl` interface | `io_devctl()` with `iofunc_devctl_default`; `DCMD_VNPU_*` in `qnx/driver/vnpu_dcmd.h`; client `devctl()` in `qnx/lib/libvnpu.c` | `VNPU CLIENT PASS node=/dev/vnpu0 ...` and `node=/dev/vnpu_mlp0 ...`, both `caps=0xf` |
| I/O privilege, PCI server, BAR mapping | `map_bars()`: `ThreadCtl(_NTO_TCTL_IO, ...)`, `pci_device_find`, `pci_device_attach`, `pci_device_read_ba`, `pci_device_write_cmd`, `mmap_device_memory`; `pci-server --config=/proc/boot/pci_server.cfg` in `qnx/image/qnx800_pci.build` | `pci-tool` lines with `1234/8020` and `1234/8030`; `vnpu-pci: BAR0@0x.../... BAR2@0x.../... mapped` |
| MSI via `InterruptAttachEvent` + `SIGEV_PULSE` | `arm_msi()`: `pci_device_find_capid(CAPID_MSI)`, `cap_msi_set_nirq`, `pci_device_cfg_cap_enable`, `SIGEV_PULSE_INT_INIT`, `InterruptAttachEvent`; `irq_pulse()` acks status and calls `InterruptUnmask` | `vnpu-pci: MSI vector=... attached`; `H20 DESCRIPTOR MSI PASS desc_off=0x3fff000 desc_len=32 irq_status=0x0` |
| Asynchronous `devctl` reply | `submit_msi()`; `io_devctl()` returns `_RESMGR_NOREPLY`; `complete_inflight()` calls `reply_submit()`, which uses `MsgReply` | `H20 DESCRIPTOR MSI PASS ...`; `VNPU CLIENT PASS node=/dev/vnpu0 ... status=0x1` |
| Timeout timer as a pulse | `arm_msi()`: `TimerCreate(CLOCK_MONOTONIC, ...)` with a `SIGEV_PULSE` event; `timer_pulse()` | `vnpu-pci: RECOVERY PASS reason=timeout`; `H20 TIMEOUT RECOVERY PASS waited_ms=...` |
| Cancel recovery (timeout, signal, killed client) | `io_unblock()`, `io_close_ocb()`, `cancel_inflight()`, `recover_device()`; `tests/qnx/vnpu_recovery_test.c` `test_timeout()`, `test_unblock()`, `test_client_death()` | `vnpu-pci: RECOVERY PASS reason=timeout`, then `reason=unblock` (the killed-client case logs `unblock` or `close`, whichever the kernel delivers first); `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`, `H20 RECOVERY ALL PASS` |
| Signal-driven shutdown | `block_stop_signals()`; `stop_thread()` uses `sigwait`, sets `stop_requested`, sends `MsgSendPulse`, no BAR access; `shutdown_once()` runs the `shutdown` recipe on the dispatch thread; `slay -Q -s SIGTERM` in the buildfile | `vnpu-pci: SHUTDOWN PASS`, `vnpu-tiny-mlp: SHUTDOWN PASS`, then `L3 done` |
| Custom IFS and startup script | `qnx/image/qnx800_pci.build`: `[virtual=x86_64,multiboot]`, `startup-x86`, `procnto-smp-instr`, `[+script] startup-script` with `procmgr_symlink`, `waitfor`, `display_msg`; built by `mkifs` in `build_ifs()` in `tests/qnx/test_l3.py` | `=== Welcome to QNX 8.0 Virtual NPU Testbed ===`, the `=== T-QNX-... ===` headers, `L3 done` |
| QNX cross toolchain | `qnx/driver/Makefile`: `qcc` with `-Vgcc_ntox86_64`, `ntox86_64-ar`, `-lpci` | every vNPU binary in the IFS |

No QNX SDP? Recorded guest logs are in [`submission/evidence/`](submission/evidence/): [`guest_log_markers.txt`](submission/evidence/guest_log_markers.txt) (key markers per chip) and [`guest_log_full.txt`](submission/evidence/guest_log_full.txt) (full serial log).

## Honest boundary

This is a pre-silicon software functional model. It is not:

- **RTL or silicon verification.** Nothing here checks RTL, timing, or a real chip.
- **A DMA or NoC model.** The CPU stages tensors and the descriptor into BAR2 SRAM with programmed I/O. The only device-initiated write is the MSI message. One operation is in flight at a time; there are no queues.
- **A performance or timing model.** `exec-delay-ns` is a constant virtual timer, `EXEC_CYCLES` is a simple per-element count, and `compute_arch.mac_units` / `clock_mhz` are metadata only. No performance numbers are reported.
- **Real compute.** Each chip's handwritten QEMU model runs four small INT8 kernels (`nop`, dot product, RELU, 4x4 matmul). The 32-byte descriptor is a fixed parameter block, not firmware or a kernel binary. Kernel names in `spec.json` are capability names; the generator implements no compute.
- **An AI stack or a general NPU framework.** The generator supports two closed programming models (below) and rejects specs outside them. Templates are flat and cannot nest.

## Reference

### Files: generated vs handwritten

| Kind | Path | Contents |
| --- | --- | --- |
| Input (hardware) | `chips/<name>/spec.json` | PCI IDs, BAR sizes, resource metadata, registers, bitfields, reset values, opcodes, submission and completion modes |
| Input (software) | `chips/<name>/recipe.json` | device node, `probe` / `reset` / `init` / `shutdown`, templates, logical operations; names registers and bits, never offsets or opcodes |
| Generated | `qemu/device/generated/vnpu_<chip>.c` | QEMU shell: PCI config, QOM type, BAR0 register semantics, reset values, BAR2 `MemoryRegion`, completion timer, MSI, model-hook dispatch, `finish` |
| Generated | `qemu/device/generated/vnpu_<chip>_hw_defs.h` | hardware definitions and the plain-C hook ABI shared by shell and model |
| Generated | `qnx/driver/generated/*`, `qnx/driver/vnpu_devctl.h` | per-chip backend descriptors, resolved recipe steps, devctl header |
| Generated | `chips/<name>/generated/manifest.json` | the three contract IDs |
| Handwritten | `qemu/device/models/<chip>/vnpu_<chip>_model.c` | behavioral model; registers hooks via `vnpu_<chip>_register_model()` and uses only the `hw_defs.h` ABI (`bar0_read` / `bar0_write`, one bounded `bar2_span`, `schedule_complete`, `finish`) |
| Handwritten | `qnx/driver/core/*`, `qnx/lib/*`, `qnx/driver/vnpu_api.h` | PCI attach, BAR mapping, Resource Manager, recipe interpreter; `libvnpu` API; logical operation types |
| Handwritten | `tests/qnx/vnpu_client.c` | the one generic client used on both chips |

Generated files are committed for review and drift detection; do not edit them by hand. `generate` never writes under `qemu/device/models/`. After editing a model, run `install-qemu`, rebuild QEMU, and re-run L2 and L3; no regeneration is needed.

### Programming models and contract IDs

A chip's programming model has three independent axes: lifecycle triggers (`probe`, `reset`, `init`, `shutdown`, always present), submission mode (`mmio_registers` or `bar2_descriptor`), and completion mode (`poll` or `msi` with an RW1C interrupt-status register). Supported combinations: MMIO registers + poll (spec schema 2.0, recipe schema 1.1) and BAR2 descriptor + one-vector MSI (spec schema 3.0, recipe schema 2.0), both over one in-flight BAR2 SRAM tensor endpoint. On `h20_lite`, a job cancelled by timeout, signal, or client close makes the Resource Manager run `reset` and `init` before the next device access, so a stale completion is never attributed to a new job.

Each manifest records `hardware_contract_id` (changes with hardware facts), `recipe_profile_id` (changes with the recipe), and `combined_backend_id` (changes with either). Descriptions, JSON formatting, and key order do not affect them. `DCMD_VNPU_QUERY_CAPS` returns the combined ID, so a guest log can be matched to its manifest.

### Create your own vNPU

Copy `chips/tiny_mlp/`, edit `spec.json` and `recipe.json`, run `generate` (it validates first), write `qemu/device/models/<chip>/vnpu_<chip>_model.c` against the generated header, rebuild QEMU, then run the unchanged QNX client. Full guide: [`tutorial/AUTHORING.md`](tutorial/AUTHORING.md).

```bash
python3 tools/gen_vchip.py validate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check   # fails if output is stale
```

### Repository layout

```text
chips/<name>/                   spec.json, recipe.json, generated/manifest.json
tools/                          gen_vchip.py (CLI), schema.py, recipe.py
qemu/device/generated/          generated QEMU shell and header per chip
qemu/device/models/<chip>/      handwritten behavioral model per chip
qnx/driver/core/, qnx/lib/      handwritten Resource Manager, recipe engine, libvnpu
qnx/driver/generated/           generated per-chip QNX backends
qnx/image/                      IFS buildfile and pci-server config
tests/generator, vchip, qnx     L1, L2, L3 tests
tutorial/                       DEMO, CODELAB, AUTHORING guides
submission/                     Devpost text, judging guide, recorded guest logs
```

### More documentation

- [`tutorial/README.md`](tutorial/README.md): pick a path by task.
- [`tutorial/DEMO.md`](tutorial/DEMO.md): the steps shown in the video, from clone to the QNX guest log.
- [`tutorial/CODELAB.md`](tutorial/CODELAB.md): the same run from clone, then Part A (change a recipe number) and Part B (change a hardware opcode in `spec.json`, regenerate, rebuild QEMU, and watch the unchanged client still pass).
- [`tutorial/AUTHORING.md`](tutorial/AUTHORING.md): define and regenerate a vNPU.
- [`tests/PLAN.md`](tests/PLAN.md): the three test layers. L1 checks inputs and the generator (no QEMU, no QNX), L2 drives the QEMU devices over qtest (no guest OS), L3 boots a QNX IFS. Hardware feature coverage is in [`tools/feature_and_test.md`](tools/feature_and_test.md).
- [`CONTRIBUTING.md`](CONTRIBUTING.md): contribution workflow.

## License

Copyright (C) 2026 QNX-vNPU-Gen authors. This project is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 2 of the License, or (at your option) any later version (SPDX: `GPL-2.0-or-later`). `LICENSE` holds the GNU GPL v2 text; GitHub shows it as GPL-2.0. The QEMU device sources are compiled into QEMU (GPL-2.0), so that combination is used under GPL v2. QNX SDP and QEMU are separate products under their own licenses and are not redistributed here.
