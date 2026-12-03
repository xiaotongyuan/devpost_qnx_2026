# QNX-vNPU-Gen

**Turn an evolving accelerator register contract into an executable QEMU PCIe device and a QNX software stack before usable silicon is available.**

Early in a chip program, software may know the PCI identity, memory capacity, compute resources, and part of the register map long before stable RTL, FPGA, emulation, or silicon exists. Those facts then change repeatedly. Without a common source, every change must be copied by hand into the virtual model, QNX driver, and tests.

QNX-vNPU-Gen makes that evolving HW/SW contract data:

- the hardware team owns `spec.json`: PCI/BAR identity, resource metadata, registers, bitfields, and hardware operations;
- the software team owns `recipe.json`: lifecycle sequences and the register programming needed by stable logical operations;
- the generator validates both inputs and emits a QEMU device shell with its hardware header, a QNX backend, and traceable contract IDs;
- a handwritten, user-owned behavioral model per chip supplies the device's compute behavior, so changing a kernel never means regenerating;
- one handwritten Resource Manager core and one `libvnpu` API run unchanged across generated chips.

For chip-interface changes, only edits to `spec.json` or `recipe.json` require regeneration; edits to handwritten models or runtime code do not.

This is a pre-silicon **software functional model**. It does not verify RTL, timing, silicon, or performance.

## Build and run at a glance

| Item | Value |
| --- | --- |
| QNX version | QNX SDP 8.0 (QNX Neutrino 8.0), tested with the SDP 8.0.6 tree layout; default path `../qnxsdp-8.0.6` |
| Target | QEMU 8.2.2 `qemu-system-x86_64`, `q35` machine, booting a custom QNX IFS; no physical hardware |
| Toolchain | from the SDP: `qcc -Vgcc_ntox86_64`, `ntox86_64-ar`, `mkifs`; on the host: Python 3.10+, `gcc`, `ninja` |
| Host | Linux x86_64; tested on Ubuntu under WSL2; native Windows and macOS not tested |
| Getting the tools | QNX SDP 8.0 is free for non-commercial use through [QNX Everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere); QEMU 8.2.2 source is [qemu-8.2.2.tar.xz](https://download.qemu.org/qemu-8.2.2.tar.xz) |
| Quick path | [`scripts/setup_qemu.sh`](scripts/setup_qemu.sh) downloads QEMU 8.2.2 and builds it with both vNPU devices; [`tutorial/DEMO.md`](tutorial/DEMO.md) has every step through the QNX guest log |

## Inputs and outputs

Two files per chip:

- `chips/<name>/spec.json`, owned by the hardware side: PCI identity, BAR sizes, registers, bitfields, opcodes, and how an operation is submitted and completed.
- `chips/<name>/recipe.json`, owned by the software side: `probe`, `reset`, `init`, `shutdown`, and the logical operations. It names registers and bits. It does not repeat offsets or opcodes.

`tools/gen_vchip.py` checks both, then writes a QEMU device shell and its header, a QNX backend and devctl header, and `chips/<name>/generated/manifest.json` with three contract IDs. The behavioral model and the Resource Manager core are not generated. The file-by-file list is below, after the demo.

## Two experiments

Demo video: [PLACEHOLDER: demo video URL]

The video is the first experiment. Follow one file from top to bottom. Each file starts at clone and contains every install and the output that means you are done. You do not need the other file to finish the one you chose.

- [`tutorial/DEMO.md`](tutorial/DEMO.md) — the video. Host check, QEMU with both devices, then the QNX 8.0 guest log.
- [`tutorial/CODELAB.md`](tutorial/CODELAB.md) — the codelab. The same run from a fresh clone, then one recipe number changed and put back.

Both files use software that is not in this repository. The commands are in the file, not here.

- Host: `git`, Python 3.10 or newer, and `gcc`. One host-side test compiles `libvnpu`. There is no extra Python package.
- QEMU: a QEMU 8.2.2 source tree, `ninja`, and the libraries that tree's `configure` step reports. The default path is `../qemu-8.2.2`.
- Guest: a licensed QNX SDP 8.0. The SDP supplies the cross compiler and `mkifs`. The default path is `../qnxsdp-8.0.6`.

Override either path with `QEMU` and `QNX_SDP`. [`tutorial/AUTHORING.md`](tutorial/AUTHORING.md) is the guide for defining your own vNPU, after either experiment.

## How the system fits together

### Generation flow

```mermaid
flowchart LR
    Spec["spec.json<br/>HW register contract"] --> Gen["gen_vchip.py<br/>validate and generate"]
    Recipe["recipe.json<br/>SW programming recipe"] --> Gen
    Gen --> SwGen["SW side<br/>generated backend + devctl"]
    Core["handwritten<br/>Resource Manager core + libvnpu"] --> Software["QNX driver + application API"]
    SwGen --> Software
    Gen --> HwGen["HW side<br/>generated vNPU shell + header"]
    Model["handwritten<br/>behavioral model"] --> Device["QEMU vNPU"]
    HwGen --> Device
```

### Runtime flow

```mermaid
flowchart LR
    App["QNX application"] --> Lib["libvnpu<br/>stable logical API"]
    Lib -->|"devctl"| ResMgr["QNX Resource Manager<br/>common core + generated backend"]
    ResMgr -->|"PCI MMIO"| Device["QEMU vNPU<br/>generated shell + handwritten model"]
    Device -.->|"same register contract later"| Hardware["RTL emulator, FPGA, or silicon"]
```

At startup the Resource Manager attaches the PCI function, maps its BARs, and executes `probe`, `reset`, and `init`. An application stages data in BAR2 SRAM and submits a logical operation through `libvnpu`. The generated backend translates that operation into resolved MMIO steps. The handwritten model for that chip executes the kernel behind the generated QEMU shell — on a virtual timer for `h20_lite`, within the START write for `tiny_mlp` — and the shell exposes status through the same register contract expected from later hardware. Completion reaches the driver by status polling or by a single MSI vector, whichever the chip's contract declares.

## Why QNX

**The problem.** AI and NPU accelerators are now part of the systems QNX serves: automotive SoCs with on-chip AI accelerators, and edge compute in medical, industrial, and robotics products. The QNX driver for such an accelerator is on the critical path, yet driver work usually waits until RTL, FPGA, or silicon is stable, and the register contract keeps changing until then. QNX-vNPU-Gen lets QNX driver work start against an executable model of that contract and stay in step with it as it changes.

**Why QNX specifically.** The driver is written in the QNX programming model it will keep after silicon arrives:

- **User-space Resource Manager.** The driver is an ordinary process that registers `/dev/vnpu0` with `resmgr_attach` and serves `devctl` messages. A client that times out, is interrupted by a signal, or is killed does not take down the driver or the system. The Resource Manager cancels the in-flight job and runs the backend `reset` and `init` recipes before the next command. `vnpu-recovery-test` runs all three cases in the guest, each followed by a successful submit (`H20 TIMEOUT RECOVERY PASS`, `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`).
- **Interrupts as messages.** The MSI vector is attached with `InterruptAttachEvent` and a `SIGEV_PULSE` event, so completion arrives as a pulse on the Resource Manager's own dispatch channel. The submit `devctl` is left unreplied (`_RESMGR_NOREPLY`) and is answered with `MsgReply` when the pulse arrives. No interrupt handler code and no `InterruptWait` thread are needed.
- **PCI through `pci-server`.** The driver finds and attaches the function, reads its BARs, and enables MSI through the `libpci` API, then maps BAR0 and BAR2 with `mmap_device_memory`.
- **Boot customization.** A custom `mkifs` buildfile defines the image and its startup script. The script starts `pci-server`, both Resource Managers, the tests, and the `SIGTERM` shutdown.

**What is not claimed.** No latency, jitter, or determinism measurements were made, and the guest runs in QEMU. This project makes no real-time performance claims. It uses QNX's process, message-passing, and interrupt-event model so that the driver written before silicon has the same structure as the production driver.

## QNX evidence map

Line numbers are for the current tree. The guest-log column names the lines printed in the QNX 8.0 guest. [`tests/qnx/test_l3.py`](tests/qnx/test_l3.py) asserts these lines.

| QNX feature | File and symbol | Where it shows in the guest log |
| --- | --- | --- |
| Resource Manager framework | `qnx/driver/core/vnpu_resmgr.c` `main()` (line 942): `dispatch_create`, `iofunc_func_init`, `iofunc_attr_init`, `resmgr_attach`, `dispatch_context_alloc`, `dispatch_block` / `dispatch_handler` loop | `vnpu-pci: /dev/vnpu0 ready contract=...`, `vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=...` |
| `devctl` interface | `vnpu_resmgr.c` `io_devctl()` (line 587) with `iofunc_devctl_default`; commands `DCMD_VNPU_*` in `qnx/driver/vnpu_dcmd.h`; client side `devctl()` in `qnx/lib/libvnpu.c` (line 74) | `VNPU CLIENT PASS node=/dev/vnpu0 ...` and `node=/dev/vnpu_mlp0 ...`, both `caps=0xf` |
| I/O privilege | `vnpu_resmgr.c` `map_bars()` (line 738): `ThreadCtl(_NTO_TCTL_IO, ...)` | precondition for the `BAR0@... mapped` line |
| PCI server and BAR mapping | `map_bars()`: `pci_device_find`, `pci_device_attach`, `pci_device_read_ba`, `pci_device_write_cmd`, `mmap_device_memory`; `pci-server --config=/proc/boot/pci_server.cfg` in `qnx/image/qnx800_pci.build` (line 16); `qnx/image/pci_server.cfg` | `pci-tool` output with `1234/8020` and `1234/8030`; `vnpu-pci: BAR0@0x.../... BAR2@0x.../... mapped` |
| MSI through `InterruptAttachEvent` + `SIGEV_PULSE` | `vnpu_resmgr.c` `arm_msi()` (line 853): `pci_device_find_capid(CAPID_MSI)`, `cap_msi_set_nirq`, `pci_device_cfg_cap_enable`, `SIGEV_PULSE_INT_INIT`, `InterruptAttachEvent`; `irq_pulse()` (line 495) acks status and calls `InterruptUnmask` | `vnpu-pci: MSI vector=... attached`; `H20 DESCRIPTOR MSI PASS desc_off=0x3fff000 desc_len=32 irq_status=0x0` |
| Asynchronous `devctl` reply | `submit_msi()` (line 533); `io_devctl()` returns `_RESMGR_NOREPLY` (line 712); `complete_inflight()` (line 456) calls `reply_submit()` (line 398) with `MsgReply` | `H20 DESCRIPTOR MSI PASS ...`; `VNPU CLIENT PASS node=/dev/vnpu0 ... status=0x1` |
| Timeout timer as a pulse | `arm_msi()`: `TimerCreate(CLOCK_MONOTONIC, ...)` (line 879) with a `SIGEV_PULSE` event; `timer_pulse()` (line 518) | `vnpu-pci: RECOVERY PASS reason=timeout`; `H20 TIMEOUT RECOVERY PASS waited_ms=...` |
| Cancel recovery (timeout, signal, killed client) | `vnpu_resmgr.c` `io_unblock()` (line 577), `io_close_ocb()` (line 568), `cancel_inflight()` (line 423), `recover_device()` (line 345); `tests/qnx/vnpu_recovery_test.c` `test_timeout()`, `test_unblock()`, `test_client_death()` | `vnpu-pci: RECOVERY PASS reason=timeout`, then `reason=unblock` for the signal case; the killed-client case logs `reason=unblock` or `reason=close`, whichever the kernel delivers first; `H20 UNBLOCK RECOVERY PASS`, `H20 CLIENT-DEATH RECOVERY PASS`, `H20 RECOVERY ALL PASS`; asserted by `test_t_qnx_12_h20_cancel_recovery` |
| Signal-driven shutdown | `vnpu_resmgr.c` `block_stop_signals()` (line 264); `stop_thread()` (line 210) uses `sigwait`, sets `stop_requested`, and sends `MsgSendPulse` (line 224) with no BAR access; `shutdown_once()` (line 175) runs the `shutdown` recipe on the dispatch thread; `slay -Q -s SIGTERM` in the buildfile (lines 47-48) | `vnpu-pci: SHUTDOWN PASS`, `vnpu-tiny-mlp: SHUTDOWN PASS`, then `L3 done` |
| Custom IFS and startup script | `qnx/image/qnx800_pci.build`: `[virtual=x86_64,multiboot]` with `startup-x86` and `procnto-smp-instr` (line 3), `[+script] startup-script` (line 8) with `procmgr_symlink`, `waitfor`, `display_msg`; built by `mkifs` in `tests/qnx/test_l3.py` `build_ifs()` (line 151) | `=== Welcome to QNX 8.0 Virtual NPU Testbed ===`, the `=== T-QNX-... ===` section headers, `L3 done` |
| QNX cross toolchain | `qnx/driver/Makefile`: `qcc` with `CFLAGS := -Vgcc_ntox86_64` (line 15), `ntox86_64-ar` (line 12), `-lpci` | every vNPU binary in the IFS; built by `make -C qnx/driver` in `build_ifs()` before `mkifs` |

Recorded guest logs are in [`submission/evidence/`](submission/evidence/): [`guest_log_markers.txt`](submission/evidence/guest_log_markers.txt) has the key markers per chip, and [`guest_log_full.txt`](submission/evidence/guest_log_full.txt) has the full serial log. Use them to check the right-hand column without a QNX SDP.

## File reference

### Inputs you edit

- `chips/<name>/spec.json` is the hardware contract. It contains PCI IDs, BAR sizes, resource metadata, registers, bitfields, reset values, hardware opcodes, and the submission and completion modes.
- `chips/<name>/recipe.json` is the software policy. It names registers and bits symbolically and defines `probe`, `reset`, `init`, `shutdown`, templates, and logical operations.

The recipe never duplicates an offset, bit position, or opcode. The generator resolves those numbers from the spec.

### Generated outputs

Each chip has exactly two tool-owned QEMU files:

- `qemu/device/generated/vnpu_<chip>.c`: the QEMU device shell. It owns PCI config space, the QOM type, BAR0 register semantics, reset and default values, the BAR2 `MemoryRegion`, the completion timer, MSI, the model-hook dispatch, and `finish`.
- `qemu/device/generated/vnpu_<chip>_hw_defs.h`: the hardware definitions and the plain-C model hook ABI shared by the shell and the model.

The other generated outputs are:

- `qnx/driver/generated/*` and `qnx/driver/vnpu_devctl.h`: per-chip backend descriptors, resolved recipe steps, and the devctl header.
- `chips/<name>/generated/manifest.json`: hardware, recipe, and combined IDs. It is the only file the generator writes into a chip's `generated/` directory.

Generated files are committed for review and drift detection, but must not be edited by hand. `generate` and `generate --check` never create, modify, or delete anything under `qemu/device/models/`.

### Handwritten behavioral model

- `qemu/device/models/<chip>/vnpu_<chip>_model.c`: the user-owned behavioral model for one chip. It registers a hook table through `vnpu_<chip>_register_model()` and reaches the device only through the ABI in `vnpu_<chip>_hw_defs.h`: `bar0_read`/`bar0_write`, one bounded `bar2_span`, per-model state, `schedule_complete`, and `finish`.
- `h20_lite`: the model snapshots the BAR2 descriptor on START, then decodes and validates it, runs the kernels, and reports through `finish`.
- `tiny_mlp`: the model reads the operand registers on the START write, runs the kernels, and reports through `finish`.
- Per-register read/write hooks default to NULL; a model sets only the hooks it needs. A chip may later have more than one model C file under its `models/<chip>/` directory.

`install-qemu` copies both the generated files and every model C file into a QEMU tree. Editing a model needs no `generate`; run `install-qemu`, rebuild QEMU, then re-run L2 and L3.

### Handwritten runtime

- `qnx/driver/core/*`: PCI attach, BAR mapping, Resource Manager frontend, validation, and recipe interpreter.
- `qnx/lib/*`: stable `libvnpu` application API.
- `qnx/driver/vnpu_api.h`: chip-independent logical operation types.
- `tests/qnx/vnpu_client.c`: one generic client that runs against both shipped chips.

`libvnpu` is part of the runtime product, not a generated artifact.

## Create your own vNPU

The shortest authoring loop is:

1. Copy `chips/tiny_mlp/` to a new chip directory.
2. Change PCI identity, BAR capacity, registers, bitfields, and supported operations in `spec.json`.
3. Change the device node and symbolic programming sequences in `recipe.json`.
4. Run `generate`; validation is automatic.
5. Write the chip's behavioral model at `qemu/device/models/<chip>/vnpu_<chip>_model.c` against the generated `vnpu_<chip>_hw_defs.h`.
6. Install the generated shell and the model into QEMU, rebuild it, and test the hardware behavior.
7. Build the QNX image and run the unchanged client through `libvnpu`.

`generate` validates `spec.json`, `recipe.json`, and their cross-references before writing anything. Use `validate` while editing, and `generate --check` to detect stale output:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py validate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
```

The generator supports a small, closed set of programming models over a single in-flight BAR2 SRAM tensor endpoint: MMIO operand registers with polled completion (spec schema 2.0, recipe schema 1.1), or BAR2 descriptor submission with one-vector MSI completion (spec schema 3.0, recipe schema 2.0). Stay inside those models when authoring a chip. The complete procedure and field guidance are in [`tutorial/AUTHORING.md`](tutorial/AUTHORING.md).

## Current model and honest boundary

The two shipped chips are two stages of one evolving contract. Three independent axes define a chip's programming model, and the generator treats them as orthogonal choices, not as values of one enum:

- **lifecycle triggers** — `probe`, `reset`, `init`, and `shutdown`. Always present, on every chip.
- **submission mode** — how an operation reaches the hardware: `mmio_registers` (operands written directly to BAR0 registers) or `bar2_descriptor` (the driver fills one fixed 32-byte little-endian descriptor in BAR2 SRAM and points the hardware at it).
- **completion mode** — how the driver learns the operation finished: `poll` (status bits) or `msi` (one MSI vector plus an RW1C interrupt-status register).

What exists today:

- two chips, `h20_lite` and `tiny_mlp`, with different PCI IDs, register layouts, bit positions, opcodes, BAR2 sizes, device names, and QNX nodes;
- one constrained recipe interpreter with flat templates and `probe`, `reset`, `init`, and `shutdown`;
- four functional kernels on both chips, implemented in each chip's handwritten model: `nop`, `int8_dot`, `int8_relu`, and `int8_matmul_4x4`;
- asynchronous execution on `h20_lite` through a `QEMUTimer` (constant `exec-delay-ns`, BUSY visible while in flight), with completion delivered as one MSI vector and an asynchronous QNX devctl reply driven by `SIGEV_PULSE`;
- cancel recovery on `h20_lite`: if an in-flight job is cancelled (timeout, signal unblock, or client close), the Resource Manager runs the backend reset and init recipes before the next device access, so a stale completion is never attributed to a new job;
- polled, synchronous completion on `tiny_mlp`;
- QNX 8.0 on an x86_64 `q35` QEMU guest.

The current `compute_arch.mac_units` and `clock_mhz` fields are architecture metadata. They do not produce a timing or throughput model. The kernel names in `spec.json` are capability names the recipe validator checks; they do not make the generator implement compute. Kernel behavior lives only in the handwritten model C files.

Not currently modeled:

- DMA of any kind. The device never reads or writes host memory: the CPU stages tensors and the descriptor into BAR2 device SRAM with programmed I/O (PIO) writes, and the only device-initiated transaction is the single MSI message write. BAR2 PIO is not DMA.
- native kernel binaries, firmware, or microcode. The 32-byte descriptor is a fixed parameter block (magic, version, opcode, three BAR2 offsets, length, flags), not code; execution always uses the four kernels in the chip's handwritten model.
- a performance or timing model. `exec-delay-ns` is a constant virtual timer and `EXEC_CYCLES` is a simple per-element count, not a simulation of hardware latency or throughput.
- arbitrary NPU architectures or arbitrary register roles;
- queues (one operation in flight at a time) or NoC behavior;
- runtime shape/precision schemas beyond the existing logical operation arguments;
- an AI inference framework or RTL verification.

Some future hardware facts may become software-queryable capability registers as the contract matures. The intended direction is one source value from which the generator derives both model configuration and register reset contents, rather than duplicated metadata and manually encoded capability defaults. Richer tensor parameters, firmware or kernel-binary upload, DMA, and queues are separate future programming-model extensions, not current features.

## Shipped examples

`h20_lite` is the late-stage contract (spec schema 3.0, recipe schema 2.0): a 64 MiB BAR2, all four logical operations (`NOP`, `INT8_DOT`, `RELU`, `MATMUL_4X4`) submitted through a fixed 32-byte descriptor in the reserved top 4 KiB of BAR2, and completion by one MSI vector.

`tiny_mlp` is the early-stage contract (spec schema 2.0, recipe schema 1.1): a 4 MiB BAR2, shuffled register offsets and shifted control/status bits, the same four logical operations programmed through direct MMIO operand registers, and polled completion.

Both use the same Resource Manager core, recipe engine, library, and generic client, and both report the same capability mask (`caps=0xf`). Their generated backends contain only chip data and resolved step tables. On the QEMU side each chip is one generated shell plus one handwritten model.

Chip names such as `h20_lite` and `tiny_mlp` are illustrative labels for a hypothetical accelerator. They do not model any vendor's product, and the project is not affiliated with or endorsed by any hardware vendor.

## Contract identity

Every generated manifest records:

- `hardware_contract_id`: changes when normalized hardware facts change;
- `recipe_profile_id`: changes when the software recipe changes;
- `combined_backend_id`: changes when either input changes.

Description text, JSON formatting, and object key order do not affect these IDs. At runtime `DCMD_VNPU_QUERY_CAPS` returns the combined ID, allowing a guest log to be matched to the exact generated manifest.

## Repository layout

```text
chips/<name>/spec.json          hardware-owned contract
chips/<name>/recipe.json        software-owned programming recipe
chips/<name>/generated/         committed manifest.json (contract IDs)
tools/gen_vchip.py              validate / generate / install-qemu CLI
tools/schema.py                 spec normalization, validation, contract ID
tools/recipe.py                 recipe validation, compilation, profile ID
qemu/device/generated/          generated QEMU shell and hardware header per chip
qemu/device/models/<chip>/      handwritten behavioral model per chip
qnx/driver/core/                handwritten Resource Manager and recipe engine
qnx/driver/generated/           generated per-chip QNX backends
qnx/lib/                        chip-independent libvnpu API
tests/generator/                input and generator-contract tests
tests/vchip/                    QEMU hardware-behavior tests
tests/qnx/                      QNX integration and application tests
tutorial/                       quickstart and chip-authoring guides
submission/                     competition submission material
```

QNX SDP, QEMU source, IFS images, and cross-compiled binaries are not part of this repository.

## Verification boundaries

Testing follows three independent boundaries:

- input and generator checks prove validation, deterministic output, resolved backend tables, and IDs;
- QEMU hardware-behavior checks use qtest without a guest OS;
- QNX integration checks boot an IFS and exercise the Resource Managers, `libvnpu`, and generic client.

The conventional CI names are L1, L2, and L3, but they are test-suite labels rather than the user workflow. Commands, prerequisites, and done criteria are in [`tests/PLAN.md`](tests/PLAN.md). Hardware feature coverage is in [`tools/feature_and_test.md`](tools/feature_and_test.md).

## More documentation

- [`tutorial/README.md`](tutorial/README.md): choose a task-oriented path.
- [`tutorial/DEMO.md`](tutorial/DEMO.md): first experiment, from clone through the QNX guest log in the video.
- [`tutorial/CODELAB.md`](tutorial/CODELAB.md): second experiment, from clone through the guest log, then one recipe number restored.
- [`tutorial/AUTHORING.md`](tutorial/AUTHORING.md): define and regenerate a vNPU.
- [`tests/PLAN.md`](tests/PLAN.md): test boundaries and commands.
- [`CONTRIBUTING.md`](CONTRIBUTING.md): contribution workflow.
- [`submission/JUDGING_GUIDE.md`](submission/JUDGING_GUIDE.md): competition verification route.

## License

GPL-2.0-or-later. This project is distributed under the GNU General Public License version 2 or, at your option, any later version; see [`LICENSE`](LICENSE). The QEMU device sources in `qemu/device/` are built into QEMU, which is licensed under GPL-2.0. QNX SDP and QEMU are separate products under their own licenses and are not redistributed here.
