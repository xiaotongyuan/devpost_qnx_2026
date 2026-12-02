# Tutorial paths

Two experiments. Each file starts from a clone and includes the host, QEMU, and QNX setup. Follow one file from top to bottom. You do not need the other file to finish.

## 1. Demo

[`DEMO.md`](DEMO.md) is the run in the demo video: host check, QEMU with both devices, QNX 8.0 guest log. Stop when both sections print `TEST PASSED`.

## 2. Codelab

[`CODELAB.md`](CODELAB.md) is a separate file. Start at its first command, even if you already read `DEMO.md`. It repeats the setup, then changes one recipe number and puts it back.

## Define or modify a vNPU

Use [`AUTHORING.md`](AUTHORING.md) after either experiment.

It explains ownership of `spec.json`, `recipe.json`, and the handwritten behavioral model, current schema limits, register and operation authoring, regeneration, contract IDs, and the additional integration work required for a new chip.

## Test the project itself

Use [`../tests/PLAN.md`](../tests/PLAN.md).

It separates input/generator checks, QEMU hardware-behavior checks, and QNX integration checks, with prerequisites and failure ownership for each boundary.

## Reference material

- [`../README.md`](../README.md): purpose, architecture, inputs, outputs, and current scope.
- [`../tools/feature_and_test.md`](../tools/feature_and_test.md): hardware feature catalog and coverage map.
- [`../tests/qnx/README.md`](../tests/qnx/README.md): manual QNX image and boot details.
- [`../CONTRIBUTING.md`](../CONTRIBUTING.md): contribution workflow.
