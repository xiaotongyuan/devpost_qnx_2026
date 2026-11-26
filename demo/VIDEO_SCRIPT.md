# Video script (target about 2:40, hard limit 3:00)

Spoken English, roughly 130 words per minute. Timecodes match the shots in [`DEMO_RUNBOOK.md`](DEMO_RUNBOOK.md). Text in *[brackets]* is on-screen action, not narration.

Core story: **two user inputs -> generated QEMU device shell (plus a handwritten model) + QNX backend -> the same common core, library, and client -> both devices pass on QNX.** And an honest limit: this is a software model, not RTL verification.

---

## 0:00-0:15 Problem and scope

*[README tab: title and "Current model and honest boundary" heading]*

> When a new accelerator is still on paper, QNX driver work waits, and every register-map change is copied by hand into the model, the driver, and the tests.
> QNX-vNPU-Gen turns that map into data. Up front: this is a software model. It does not verify RTL or silicon.

## 0:15-0:40 Two inputs, two chips

*[Editor: `chips/tiny_mlp/spec.json`, scroll the registers. Then `recipe.json`. Then run command A in the terminal.]*

> Each chip has two inputs. The hardware team writes the spec: PCI identity, registers, bit positions, opcodes. The software team writes a recipe: how to probe, reset, and run an operation, in symbolic steps.
> h20_lite is device 8020, START on bit zero. tiny_mlp is device 8030, START on bit four. The recipe names registers and bits, never offsets.

## 0:40-1:10 Validate, generate, check

*[Terminal: command B, `scripts/run_demo.sh`. Let the sections scroll; pause on the ID lines.]*

> One command validates both chips, checks that every generated file is current, and runs the generator tests. No QEMU and no QNX needed.
> Each chip gets three IDs: hardware contract, recipe profile, and a combined backend ID. Edit the spec or the recipe, and the combined ID changes.

## 1:10-1:30 Generated, not handwritten

*[Terminal: command C. Editor: `tiny_mlp_backend.c`, highlight START offset `0x4u` and mask `0x10u`.]*

> The generator writes a QEMU PCIe device shell and a QNX backend. This file says it: auto-generated, do not edit.
> "Set START" became offset 0x4, mask 0x10. The Resource Manager only executes these resolved numbers.

## 1:30-2:30 QNX: same core, same client, two devices

*[Terminal: command D. Wait for the marker block. Pause on each group as you speak.]*

> Now QNX 8, booted in QEMU with both devices. The PCI tool sees both IDs. Each Resource Manager runs probe first: PROBE PASS. Both are the same handwritten core, linked with a different generated backend.
> *[point at MSI and poll lines]* h20_lite submits a fixed 32-byte descriptor in its BAR2 window and finishes with one MSI vector; the driver replies to the application asynchronously. tiny_mlp writes operand registers and polls. Two completion modes, one core.
> *[point at the RECOVERY lines]* Cancel a job three ways — a timeout, a signal, a killed client — and each time the driver resets and re-inits the device before the next command, so no stale completion lands on a new job.
> *[point at the two VNPU CLIENT PASS lines]* The key lines: one client binary, built once against the public library, runs all four operations on both device nodes. Same capability mask, different combined IDs.
> *[point at UNSUPPORTED line]* An unknown operation is refused with ENOTSUP before touching a register.
> *[point at SHUTDOWN lines]* Finally the core gets a signal, runs the shutdown recipe on each device, and prints SHUTDOWN PASS.

## 2:30-2:50 IDs tie the guest to the generator

*[Terminal: command E.]*

> The IDs printed in the guest equal the IDs in the generator's manifests, and a test checks that.

## 2:50-3:00 Close

*[README tab, repository URL visible: https://github.com/xiaotongyuan/devpost_qnx_2026]*

> The tests are written independently of the generator, and there is a hands-on codelab. It models BAR2 SRAM tensor endpoints with descriptor or doorbell submission, nothing more. Thanks for watching.

---

## Word budget

About 380 spoken words in total. At 130 words per minute that is about 2:55, within the hard limit. If you run long, cut in this order:

1. the unknown-operation ENOTSUP sentence (1:30-2:30 block);
2. the three-ID sentence (0:40-1:10 block);
3. the resolved-numbers sentence (1:10-1:30 block), keeping only "auto-generated, do not edit".

## Things not to say

- No performance, throughput, or speed-up numbers: none were measured. `exec-delay-ns` is a constant virtual timer, not a hardware timing figure.
- Do not call it RTL verification, an emulator of a real chip, DMA or NoC support, or an AI inference demo. The descriptor is a fixed parameter block, not microcode or a kernel binary; BAR2 PIO staging is not DMA. The guest runs four small INT8 kernels: NOP, dot product, RELU, and 4x4 matmul.
- Do not say the generator implements the kernels: the four kernels live in each chip's handwritten QEMU model, behind the generated device shell.
- Do not claim templates can nest, or that arbitrary NPUs are supported.
- Do not claim users or adoption.
