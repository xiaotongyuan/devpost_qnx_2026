# Authoring a vNPU contract

This guide explains how to create or modify a chip definition, and write its behavioral model, inside the current BAR2 SRAM tensor-endpoint models: MMIO operand registers with polled completion (spec schema 2.0, recipe schema 1.1) or BAR2 descriptor submission with MSI completion (spec schema 3.0, recipe schema 2.0).

Use [`CODELAB.md`](CODELAB.md) first if you only want to run the shipped demo. This guide changes source inputs, generated outputs, and the chip's handwritten behavioral model.

## The two source inputs and one model

Each chip has two independently owned contract files:

- `spec.json` records objective hardware facts: PCI/BAR identity, architecture metadata, registers, named bits, and hardware operations.
- `recipe.json` records software policy: the QNX device node, lifecycle sequences, and the MMIO steps implementing stable logical operations.

Generated C is not a source input. Never patch `qemu/device/generated/*`, `qnx/driver/generated/*`, or `chips/*/generated/*` directly.

Each chip also has a handwritten, user-owned behavioral model, `qemu/device/models/<chip>/vnpu_<chip>_model.c`. The generator never writes, rewrites, or deletes it; `generate` and `generate --check` do not look at it. Per chip the tool-owned QEMU files are exactly `qemu/device/generated/vnpu_<chip>.c` and `qemu/device/generated/vnpu_<chip>_hw_defs.h`.

```mermaid
flowchart LR
    Hardware["Hardware team<br/>spec.json"] --> Compiler["validate and generate"]
    Software["Software team<br/>recipe.json"] --> Compiler
    Compiler --> Device["QEMU device shell<br/>+ hw_defs header"]
    Model["Handwritten<br/>behavioral model"] --> Behavior["QEMU device behavior"]
    Device --> Behavior
    Compiler --> Driver["Resolved QNX backend"]
    Compiler --> Evidence["Manifest and contract IDs"]
```

## 1. Start from the closest chip

Copy `tiny_mlp` for the MMIO doorbell plus poll model (spec schema 2.0, recipe schema 1.1). Copy `h20_lite` for descriptor submission plus MSI completion (spec schema 3.0, recipe schema 2.0). Both implement all four kernels in their handwritten models.

```bash
cp -R chips/tiny_mlp chips/my_vnpu
```

The `chips/` copy covers the contract inputs only. The behavioral model for the new chip is written in step 5.

Before generating, change at least:

- `chip_name`;
- `qemu_device_name`;
- PCI `device_id` and, if appropriate, `revision_id`;
- `profile_name`;
- `device_node`.

Every device in one QEMU build needs a unique QEMU device name and PCI identity. Every Resource Manager running in one guest needs a unique `/dev/<name>`.

## 2. Describe the hardware contract

Edit `chips/my_vnpu/spec.json`.

### PCI and memory

The `pcie` object defines:

- vendor, device, and revision IDs;
- BAR0 MMIO size;
- BAR2 SRAM capacity;
- the `msi` object (`enabled`, `vectors`; one vector today).

BAR0 contains control/status registers. BAR2 is the byte-addressed SRAM the chip's model operates on through a bounded span.

### Submission and completion (schema 3.0)

Spec schema 3.0 adds two orthogonal axes on top of the 2.0 MMIO-doorbell profile:

- `submission.mode`: `mmio_registers` (the 2.0 behavior: operands written to BAR0 registers) or `bar2_descriptor` (one fixed 32-byte little-endian descriptor in the reserved top 4 KiB of BAR2; the driver writes its BAR2 offset to the `desc_offset` register and the length to the `desc_length` register before the doorbell). The `submission.descriptor` object fixes the descriptor `magic` and `version`.
- `completion.mode`: `poll` (the 2.0 behavior) or `msi` (one MSI vector plus an RW1C `irq_status` register with IRQ_DONE/IRQ_ERR bits).

A 2.0 spec is interpreted as `mmio_registers` plus `poll`. These axes are independent of the lifecycle triggers (`probe`, `reset`, `init`, `shutdown`), which every chip has. The descriptor is a fixed parameter block, not microcode or a kernel binary.

### Resource metadata

`compute_arch.mac_units` and `clock_mhz` currently describe architecture intent. They do not change QEMU execution latency or throughput.

Do not assume that adding a metadata field automatically creates a capability register. In the current schema, a software-visible capability must still be represented by a register and reset value. If the same fact appears in both places, document which value is authoritative and keep them synchronized.

The intended future direction is for one resource value to generate both model configuration and a capability register value. That derivation is not implemented yet.

### Hardware operations

Each item in `compute_arch.supported_ops` defines:

- a symbolic hardware name;
- an opcode;
- a kernel capability name or `null`.

The kernel names the validator currently accepts are:

- `nop`;
- `int8_dot`;
- `int8_relu`;
- `int8_matmul_4x4`.

A kernel name is a capability name that the recipe validator checks against the logical operation. It does not make the generator implement compute: the generator emits no kernel code. `"kernel": null` reserves and publishes a hardware opcode in the generated header, and the recipe cannot advertise it as a supported logical operation. Both shipped chips list all four opcodes with non-null kernels, and both handwritten models implement them.

Execution behavior is written only in the chip's handwritten model C file. Adding or renaming a kernel in JSON does not add behavior; the model must implement it, with independent QEMU behavior tests.

### Registers and bits

Every register defines a symbolic name, byte offset, access policy, reset value, role, and optional named bits.

The current schema accepts a closed role set:

- required control roles such as `id`, `ctrl`, `status`, `opcode`, `src_a`, `dst`, and `len`;
- optional roles including `info`, `src_b`, `cycles`, `gp_rw`, and `gp_ro`;
- schema 3.0 roles: `desc_offset` and `desc_length` (required with `bar2_descriptor` submission, which then drops the operand-role requirement) and `irq_status` (required with `msi` completion; it is the only RW1C access type, and `msi` also requires a `CTRL_IRQ_EN` bit in the `ctrl` register).

Recipes refer to register and bit names, never offsets or masks. This allows offsets and bit positions to move without duplicating numeric values in software policy.

Keep these rules in mind:

- register offsets must be aligned, unique, and inside BAR0;
- writes require an RW register;
- named bit positions must fit the register;
- reset values must be valid for the declared register;
- role requirements must remain compatible with the current shell and model hook interface.

## 3. Describe the software recipe

Edit `chips/my_vnpu/recipe.json`.

### Device node

`device_node` must be one safe component under `/dev/`, for example `/dev/my_vnpu0`.

### Lifecycle

All four lifecycle fields are required:

- `probe`: verify that the expected device is present, normally with `read_expect`;
- `reset`: return the engine to a known state;
- `init`: enable required features; it may be empty;
- `shutdown`: quiesce or reset the engine before exit.

The common Resource Manager executes `probe`, `reset`, and `init` after mapping the BARs. It executes `shutdown` once when handling `SIGTERM` or `SIGINT`.

Lifecycle recipes are not public application operations.

### Operation templates

A template is one complete, flat sequence of steps. Templates cannot invoke other templates.

The usual doorbell sequence (recipe schema 1.1) is:

1. write the operation opcode with `write_hw_op`;
2. write `src_a`, optional `src_b`, `dst`, and `len`;
3. set the START bit;
4. poll DONE or ERROR with a finite bound;
5. read normalized status and optional cycle data;
6. end.

Available actions include `write_arg`, `write_imm`, `write_hw_op`, `set_bits`, `clear_bits`, `poll_any`, `poll_all`, `read_result`, `read_expect`, and `end`. Recipe schema 2.0 adds two more:

- `write_descriptor` (requires `bar2_descriptor` submission): the engine fills the fixed 32-byte little-endian descriptor at the backend's reserved BAR2 offset with magic/version/size, the bound hardware opcode, the submit arguments, and `flags`; then writes that BAR2 offset to the `desc_offset` register and the length to the `desc_length` register. It binds `hw_op` exactly like `write_hw_op`.
- `wait_irq` (requires `msi` completion): wait up to `timeout_ms` for the named `irq_status` bits, then acknowledge them write-1-to-clear. The Resource Manager suspends the devctl here and replies asynchronously when the MSI pulse arrives.

Cross-validation is per model and also enforces step order: descriptor submission forbids `write_hw_op`/`write_arg`; poll completion forbids `wait_irq`, and MSI completion requires exactly one `wait_irq` after the opcode step. The run recipe writes `CTRL.START` exactly once, follows it with exactly one completion step (`wait_irq`, or a poll for polled chips), and reads the result status exactly once after that completion — for descriptor chips the full order is `write_descriptor` → START → `wait_irq` → `read_result status`. A `wait_irq` must name every completion bit (`IRQ_DONE` and `IRQ_ERR`). RW1C registers accept only `write_imm` among writes.

There is no jump, general loop, embedded C, or nested template in the current recipe language. The descriptor is filled from fixed fields by the engine; recipes never parse or author raw descriptor bytes.

### Logical operations

An operation binds:

- one stable logical operation exposed by `vnpu_api.h`;
- one hardware operation from the spec;
- either a template or inline steps.

The current stable logical set is `NOP`, `INT8_DOT`, `RELU`, and `MATMUL_4X4`. A recipe may expose only the subset backed by non-null kernel capabilities in its hardware spec; both shipped chips expose all four.

Shape and precision are not generic template parameters today. The public submit structure supplies the existing source, destination, and length arguments only. General GEMM dimensions, data types, microcode, and kernel binaries require a future API and programming-model extension.

## 4. Generate and inspect

Run:

```bash
python3 tools/gen_vchip.py generate --spec chips/my_vnpu/spec.json
```

Generation validates both JSON files and all symbolic cross-references before writing output. It writes only the generated shell and header, the QNX backend files, and the manifest; it never touches `qemu/device/models/`. During editing, the faster input-only command is:

```bash
python3 tools/gen_vchip.py validate --spec chips/my_vnpu/spec.json
```

After generation:

```bash
cat chips/my_vnpu/generated/manifest.json
git status --short
python3 tools/gen_vchip.py generate --spec chips/my_vnpu/spec.json --check
```

Review generated differences rather than only checking that the command passed:

- Changes to `qemu/device/generated/*` should follow hardware-contract changes.
- QNX backend changes should follow hardware or recipe changes.
- `hardware_contract_id` should change only for normalized hardware facts.
- `recipe_profile_id` should change only for normalized recipe facts.
- `combined_backend_id` should change for either.

Formatting, object key order, and description-only changes do not alter IDs.

## 5. Write the behavioral model

Create `qemu/device/models/my_vnpu/vnpu_my_vnpu_model.c`. It includes only the generated `vnpu_my_vnpu_hw_defs.h` and uses the plain-C hook ABI declared there. Copy the shipped model that matches your submission mode: `models/tiny_mlp/vnpu_tiny_mlp_model.c` for register parameters, or `models/h20_lite/vnpu_h20_lite_model.c` for descriptors.

The responsibilities are split as follows:

| Generated shell (`vnpu_<chip>.c`) | Handwritten model (`vnpu_<chip>_model.c`) |
| --- | --- |
| PCI config space, QOM type, BAR0 register semantics, defaults and reset, the BAR2 `MemoryRegion`, the completion timer, MSI, hook dispatch, and `finish` | register-parameter or descriptor decode and validation, the kernels, and the call to `finish` |

- `h20_lite`: the model snapshots the BAR2 descriptor when it sees the START write, calls `schedule_complete`, then decodes and validates the snapshot in `on_complete`, runs the ops, and calls `finish`.
- `tiny_mlp`: the model reads the operand registers in its START hook, runs the ops, and calls `finish` before returning.

The model reaches the device only through `bar0_read` / `bar0_write`, one bounded `bar2_span`, `get_model_data` / `set_model_data`, `schedule_complete`, and `finish`. It registers one hook table with `vnpu_<chip>_register_model()` from a constructor. The per-register `on_reg_*_read` / `on_reg_*_write` hooks default to NULL; set only the ones the chip needs. A chip may later split its model across several C files in the same `models/<chip>/` directory.

## 6. Integrate and verify

Install the generated shells and handwritten models, then rebuild:

```bash
python3 tools/gen_vchip.py install-qemu --qemu-dir ../qemu-8.2.2
ninja -C ../qemu-8.2.2/build qemu-system-x86_64
```

`install-qemu` regenerates the shells, then copies both `qemu/device/generated/` and `qemu/device/models/` files into the QEMU tree. Two sources with the same basename are an error. After you change only a model, you do not need to regenerate: rerun `install-qemu` (or `install-qemu --no-generate`), rebuild QEMU, then rerun L2 and L3.

A new chip also needs independently authored behavior checks under `tests/vchip/`. Tests should pin the intended PCI, register, SRAM, and operation behavior rather than deriving expected values from generated files.

To run the new chip in QNX, add its generated backend to the QNX build and image configuration, then exercise it through `libvnpu`. The current shipped build is wired for `h20_lite` and `tiny_mlp`; creating JSON alone does not automatically add a third Resource Manager binary or guest test.

See [`../tests/PLAN.md`](../tests/PLAN.md) for which verification boundary owns each type of failure.

## Safe practice change

To learn the regeneration boundary without creating a chip, change the poll bound in `chips/tiny_mlp/recipe.json` from `10000` to `20000`.

Then run:

```bash
python3 tools/gen_vchip.py validate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
git status --short
```

Expected effects:

- the recipe changes;
- the generated `tiny_mlp` backend changes;
- the manifest changes;
- `hardware_contract_id` stays unchanged;
- `recipe_profile_id` and `combined_backend_id` change;
- the generated QEMU shell and header stay unchanged, and no handwritten model changes.

Restore the original value, regenerate, and require an empty `git status` before continuing:

```bash
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json
python3 tools/gen_vchip.py generate --spec chips/tiny_mlp/spec.json --check
git status --short
```

## Programming-model roadmap

Descriptor submission and MSI completion are current features, not roadmap items. Treat these as separate future extensions rather than fields to improvise in the current schema:

- richer tensor submission with dimensions, strides, layouts, and precision;
- capability registers derived from architecture-resource fields;
- firmware, microcode, or kernel-binary upload and execution (the current 32-byte descriptor is a fixed parameter block, not code);
- queueing and host-memory DMA (the current model has one in-flight operation and CPU-programmed BAR2 SRAM only);
- timing or throughput behavior derived from compute resources.

Each extension must update the hardware contract, recipe or descriptor model, the generated shell and handwritten QEMU model, stable application API, QNX backend, and tests together.
