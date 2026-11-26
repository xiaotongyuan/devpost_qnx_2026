# Tutorial paths

Choose the task you want to complete.

## Run the shipped demo

Start with [`CODELAB.md`](CODELAB.md).

It takes the existing `h20_lite` and `tiny_mlp` inputs through generation, optional QEMU installation (generated shells plus handwritten models), and an optional QNX boot. The shortest path needs only Python 3.10+ and `gcc`.

## Define or modify a vNPU

Use [`AUTHORING.md`](AUTHORING.md).

It explains ownership of `spec.json`, `recipe.json`, and the handwritten behavioral model, current schema limits, register and operation authoring, regeneration, contract IDs, and the additional integration work required for a new chip.

## Test the project itself

Use [`../tests/PLAN.md`](../tests/PLAN.md).

It separates input/generator checks, QEMU hardware-behavior checks, and QNX integration checks, with prerequisites and failure ownership for each boundary.

## Reference material

- [`../README.md`](../README.md): purpose, architecture, inputs, outputs, and current scope.
- [`../tools/feature_and_test.md`](../tools/feature_and_test.md): hardware feature catalog and coverage map.
- [`../tests/qnx/README.md`](../tests/qnx/README.md): manual QNX image and boot details.
- [`../CONTRIBUTING.md`](../CONTRIBUTING.md): contribution workflow.
