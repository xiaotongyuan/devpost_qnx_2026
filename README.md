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

MIT. See [`LICENSE`](LICENSE). QNX SDP and QEMU are separate products under their own licenses and are not redistributed here.
