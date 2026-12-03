# Tutorial paths

Start with [`CODELAB.md`](CODELAB.md) for the complete QNX 8.0 hands-on walkthrough. Choose [`DEMO.md`](DEMO.md) if you only want the shorter path that reproduces the demo video. Each file starts from a fresh clone and includes host, QEMU, and QNX setup; follow one file from top to bottom.

## 1. Codelab (recommended first)

[`CODELAB.md`](CODELAB.md) is the primary tutorial and the single codelab entry for judging. It takes you from a fresh clone through generation, contract inspection, a two-part exercise (evolving a recipe poll bound, then evolving a hardware-contract opcode while the QNX application stays unchanged), QEMU build + qtest, how QNX 8.0 sees and drives the PCIe devices (`pci-server`, BAR `mmap`, `devctl`, MSI via `InterruptAttachEvent` + `SIGEV_PULSE`, and cancel recovery), and booting the QNX 8.0 guest.

## 2. Demo video reproduction

[`DEMO.md`](DEMO.md) is the shorter path matching the demo video: clone, host check, QEMU with both devices, and the QNX 8.0 guest log. Stop when both sections print `TEST PASSED`.

## Define or modify a vNPU

Use [`AUTHORING.md`](AUTHORING.md) after finishing the codelab or demo.

It explains ownership of `spec.json`, `recipe.json`, and the handwritten behavioral model, current schema limits, register and operation authoring, regeneration, contract IDs, and the additional integration work required for a new chip.

## Test the project itself

Use [`../tests/PLAN.md`](../tests/PLAN.md).

It separates input/generator checks, QEMU hardware-behavior checks, and QNX integration checks, with prerequisites and failure ownership for each boundary.

## Reference material

- [`../README.md`](../README.md): purpose, architecture, inputs, outputs, and current scope.
- [`../tools/feature_and_test.md`](../tools/feature_and_test.md): hardware feature catalog and coverage map.
- [`../tests/qnx/README.md`](../tests/qnx/README.md): manual QNX image and boot details.
- [`../CONTRIBUTING.md`](../CONTRIBUTING.md): contribution workflow.
