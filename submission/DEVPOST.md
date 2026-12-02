# Devpost submission text

Copy each section into the matching Devpost field. The demo video link, written as a bracketed PLACEHOLDER marker, must be filled in before submitting.

## Project name

QNX-vNPU-Gen

## Tagline

Write a chip spec and a driver recipe; get a QEMU PCIe device and a QNX Resource Manager backend, and bring up QNX before the silicon exists.

## Links

- Repository: https://github.com/xiaotongyuan/devpost_qnx_2026
- Demo video (under 3 minutes): [PLACEHOLDER: demo video URL]
- Demo steps, from clone to the QNX guest log: `tutorial/DEMO.md` in the repository
- Quickstart: `tutorial/CODELAB.md` in the repository
- Chip authoring guide: `tutorial/AUTHORING.md` in the repository

## Inspiration

Driver bring-up for a new accelerator normally starts when silicon or an emulation platform arrives. Before that, the register map keeps changing, and each change has to be copied by hand into the virtual model, the QNX driver, and the tests. We wanted the register map and the programming sequence to be data that two teams own separately, with everything downstream generated and every output traceable to the exact inputs that produced it.

## What it does

For each chip you write two files:

- `spec.json`, owned by the hardware side: PCI identity, registers, bit positions, opcodes, and the kernel capability name each operation advertises.
- `recipe.json`, owned by the software side: the QNX device node, lifecycle recipes (`probe`, `reset`, `init`, `shutdown`), and the logical operations, written as symbolic steps that name registers and bits but never offsets.

`tools/gen_vchip.py` validates both, then generates a QEMU PCIe device shell with its hardware header, a per-chip QNX backend (a resolved descriptor and step table), and a manifest with three SHA-256 IDs: hardware contract, recipe profile, and combined backend. Each chip's compute behavior lives in a handwritten, user-owned QEMU model that the generator never touches.

One handwritten QNX Resource Manager core, one `libvnpu` library, and one generic client run unchanged against every generated chip. The repository ships two different chips that read like two stages of one evolving contract. `tiny_mlp` is the early stage (spec schema 2.0, recipe schema 1.1): operands written straight to MMIO registers, completion polled. `h20_lite` is the late stage (spec schema 3.0, recipe schema 2.0): the driver fills a fixed 32-byte little-endian descriptor in a reserved BAR2 window, a `QEMUTimer` executes the operation asynchronously, and completion arrives as one MSI vector delivered to the driver as a `SIGEV_PULSE` with an asynchronous devctl reply. Lifecycle triggers, submission mode, and completion mode are orthogonal axes of the contract, not one enum. The two chips also differ in PCI IDs, register names and offsets, START/DONE bit positions, opcodes, BAR2 size, QEMU device name, and QNX node. In the demo, QNX 8.0 boots with both devices; each Resource Manager runs `probe`; the same `vnpu-client` binary runs all four logical operations (`NOP`, `INT8_DOT`, `RELU`, `MATMUL_4X4`) on `/dev/vnpu0` and `/dev/vnpu_mlp0` and reports `caps=0xf` on both; both print different combined backend IDs that match the generator's manifests; and each shuts down through its `shutdown` recipe.

## How we built it

- Python standard-library generator and validator (schema, recipe compiler, template expansion, ID computation). Generation is deterministic and `generate --check` fails on any stale output.
- A generated QEMU 8.2.2 PCI device shell per chip (`qemu/device/generated/vnpu_<chip>.c` plus `vnpu_<chip>_hw_defs.h`): PCI/QOM, BAR0 register semantics, defaults and reset, the BAR2 SRAM region, the completion timer, MSI, and a plain-C hook ABI. A handwritten model per chip (`qemu/device/models/<chip>/vnpu_<chip>_model.c`) implements four INT8 kernels (`nop`, dot product, RELU, 4x4 matmul); the `h20_lite` model also snapshots, decodes, and validates the descriptor. The shell adds asynchronous execution on a `QEMUTimer` and one MSI vector with an RW1C status register.
- A handwritten, chip-independent QNX Resource Manager and recipe interpreter that only executes resolved numeric steps, plus the public `libvnpu` API. The MSI path attaches the vector with `InterruptAttachEvent`/`SIGEV_PULSE` and replies to the blocked submit devctl when the completion pulse arrives.
- Three test layers written by hand: L1 (generator, no QEMU or QNX; 72 tests), L2 (qtest against QEMU, no guest OS; 54 tests), L3 (QNX IFS booted in QEMU; 12 tests).
- A task-oriented quickstart, a separate chip-authoring guide, a demo flow script, and a repository hygiene checker that helps keep QNX proprietary material out of the public tree.

## Challenges

- Keeping the handwritten core genuinely chip-independent: chip facts live only in the generated backend, and tests assert the library and client contain no chip identity.
- Making recipes expressive enough for real bring-up (poll bounds, read-and-compare probes, bit read-modify-write) while having no jumps, loops, or embedded C, so every recipe can be validated and every poll must terminate.
- Defining IDs that change when behaviour changes but not for comments or formatting.
- Running QNX signal-driven shutdown safely: the signal path only sets a flag; MMIO runs once on the Resource Manager thread.
- Being strict about scope: the generator supports a small, closed set of programming models and rejects specs outside them.

## Accomplishments we are proud of

- Two different chips — including two genuinely different submission and completion modes — driven by one unchanged Resource Manager core, library, and client binary in a real QNX guest.
- Lifecycle recipes (`probe`, `reset`, `init`, `shutdown`) with visible `PROBE PASS` and `SHUTDOWN PASS` evidence per device.
- A working MSI path end to end: generated PCI capability and `QEMUTimer` completion in QEMU, `SIGEV_PULSE` delivery and asynchronous devctl reply in QNX, verified both by qtest and in the guest.
- Cancel recovery proven in the guest: a job cancelled by a timeout, a signal, or a killed client makes the Resource Manager run the backend reset and init recipes before the next command, so a stale completion is never attributed to a new job (`H20 RECOVERY ALL PASS`).
- Traceability: the combined backend ID printed by the guest equals the ID in the generator's manifest, and a test checks it.
- Independent evidence: authored tests that pin the shipped chips, so generator regressions are caught rather than accepted.
- An authoring exercise that changes a recipe, shows exactly which IDs move, and restores cleanly.

## What we learned

- Splitting hardware facts from programming steps removes most of the duplicated editing in a bring-up flow.
- Content-derived IDs make guest logs self-describing.
- A small, closed programming model is easier to validate and to test than a general one.
- Test layers should fail independently; running QNX tests to "prove" a QEMU model hides bugs.

## What's next

- Capability registers derived from the same architecture-resource values used to configure the model, eliminating duplicated hardware facts.
- Additional programming models beyond the current two, such as richer shape/precision parameters, queueing, or host-memory DMA, each with its own contract and tests.
- Richer recipe actions where a real chip needs them, still without embedded C.
- Support for more QNX versions and hosts, and CI that runs L1 and L2 on every change.
- Optionally compare the model against measurements from real hardware if and when it becomes available.

## Honest limits

- This is a software model of BAR2 SRAM tensor endpoints. It does not verify RTL, silicon, timing, or performance, and we report no performance numbers: `exec-delay-ns` is a constant virtual timer, not a latency figure.
- No DMA and no NoC model: the CPU stages tensors and the descriptor into device SRAM with PIO writes; the only device-initiated transaction is the single MSI message. The 32-byte descriptor is a fixed parameter block, not microcode, firmware, or a kernel binary — execution always uses the four kernels in the chip's handwritten model. Templates are flat and cannot nest.
- Not a generic PCIe protocol generator or a framework for arbitrary NPUs, and not an AI inference stack: the guest runs four small INT8 kernels (NOP, dot product, RELU, 4x4 matmul) on both chips. Kernel names in `spec.json` are capability names; the generator does not implement compute.
- Tested with QEMU 8.2.2 and QNX SDP 8.0 on an x86_64 `q35` guest. The QNX SDP is proprietary, is not included, and must be installed by the user.
- We have no users or adoption data to report.

## Built with

Python 3, C, QNX Neutrino 8.0 (Resource Manager, `devctl`, PCI server), QEMU 8.2.2 (QOM PCI device, qtest), JSON, Mermaid.

## Prize categories

### Developer Tooling (main category)

QNX-vNPU-Gen is a developer tool: it removes the hand-copying between a hardware register map, a virtual model, a QNX driver, and tests.

| Angle | Evidence in the repository |
| --- | --- |
| It solves a real developer problem | pre-silicon driver bring-up with a changing register map; see the top of `README.md` |
| It works | `scripts/run_demo.sh --all` runs validate, `generate --check`, L1, L2, and L3 with real output; see `submission/JUDGING_GUIDE.md` |
| It is usable by others | two inputs, one CLI (`validate` / `generate` / `install-qemu`), `generate --check` for CI, precise validation errors naming the JSON field |
| It is trustworthy | three test layers written independently of the generator; content-derived IDs matched between generator and guest |
| It is honest | scope section in the README; no unsupported claims |

### Best Codelab / Tutorial

`tutorial/CODELAB.md` is a standalone path. It starts from clone and does not depend on `tutorial/DEMO.md`:

- host tools, a QEMU 8.2.2 tree, and a licensed QNX SDP 8.0, with the commands in the file;
- generation, a change-and-restore of one recipe number, the QEMU build, and the QNX guest log, each with the output that means that step is done;
- troubleshooting and where to go next.

`tutorial/DEMO.md` is the shorter video path: the same machines, stopping at the guest log, with no recipe edit.

`tutorial/AUTHORING.md` separately teaches the two-input contract, register and recipe authoring, regeneration boundaries, and contract IDs. `tutorial/README.md` routes readers by task instead of by test layer.
