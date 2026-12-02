# Public release checklist

Run through this before pushing the repository or submitting. Every item is something you can check with a command or by opening a file.

## 1. Content

- [ ] `python3 scripts/check_public_repo.py` reports `OK`.
- [ ] `python3 scripts/check_public_repo.py --strict` reports `OK` (the demo video placeholder is replaced and no unresolved placeholder markers are left).
- [ ] Search by hand for non-English text and personal details, because the script only blocks specific patterns:

  ```bash
  rg -n -P '[\x{4e00}-\x{9fff}]' .          # CJK text
  rg -n -i 'todo|fixme|xxx' .               # leftover notes
  ```

- [ ] README claims match what the code does today (two chips: spec 2.0 / recipe 1.1 doorbell + poll on `tiny_mlp`, spec 3.0 / recipe 2.0 descriptor + one-vector MSI on `h20_lite`; four kernels on both, implemented in the handwritten QEMU models rather than the generator; no DMA, no kernel binaries, no performance model, no RTL verification).
- [ ] No performance, user-count, or "verified silicon" claims anywhere in `README.md`, `tutorial/`, `submission/`.

## 2. Nothing proprietary

- [ ] `git ls-files` (or `git ls-files -co --exclude-standard`) lists no `*.ifs`, `*.o`, `*.a`, `*.so`, ELF binaries, `__pycache__`, or license files.
- [ ] No QNX SDP directory, QEMU source/build tree, or QNX configuration directory is inside the repository.
- [ ] `qnx/image/` contains only `qnx800_pci.build`, `pci_server.cfg`, and `NOTES.md` as tracked files.
- [ ] No absolute local paths in any tracked file (the checker covers `/home`, `/Users`, `/mnt/<drive>`, Windows user paths, and QNX license paths).

## 3. Reproducibility from a clean clone

- [ ] `git clone` into an empty directory, then `scripts/run_demo.sh` passes (validate, `generate --check`, L1: 72 tests) with only Python and `gcc`.
- [ ] `generate --check` passes for both chips, which proves the committed generated files match the inputs.
- [ ] Ownership is intact: per chip the only tool-owned QEMU files are `qemu/device/generated/vnpu_<chip>.c` and `qemu/device/generated/vnpu_<chip>_hw_defs.h`, there is no `drv_defs.h`, `hw_defs.h`, or register-table C file, and `qemu/device/models/<chip>/vnpu_<chip>_model.c` is committed as handwritten source.
- [ ] If a QEMU build is available: `scripts/run_demo.sh --l2` passes (45 + 9 = 54 tests, no skips).
- [ ] If a QNX SDP is available: `scripts/run_demo.sh --qnx` shows two sections, `vnpu-h20` then `vnpu-tiny-mlp`. Each has `PROBE PASS`, four task lines including `INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10`, then `MSI vector=` or `completion poll`, and `SHUTDOWN PASS`. The raw log (`python3 tests/qnx/test_l3.py --print-log`) still has `H20 DESCRIPTOR MSI PASS`, `TINY POLL PASS`, the three cancel-recovery cases ending in `H20 RECOVERY ALL PASS`, and two `VNPU CLIENT PASS` lines with `caps=0xf`.
- [ ] Demo path: follow `tutorial/DEMO.md` once from the top, without opening `CODELAB.md`.
- [ ] Codelab path: follow `tutorial/CODELAB.md` once from the top, without opening `DEMO.md`.
- [ ] Authoring: follow section 4 of `tutorial/CODELAB.md` (change the tiny_mlp poll bound, regenerate, restore).

## 4. Documentation set

- [ ] Present: `README.md`, `LICENSE`, `CONTRIBUTING.md`, `PUBLIC_RELEASE_CHECKLIST.md`.
- [ ] Present: `tutorial/README.md`, `tutorial/DEMO.md`, `tutorial/CODELAB.md`, `tutorial/AUTHORING.md`, `submission/DEVPOST.md`, `submission/JUDGING_GUIDE.md`.
- [ ] `demo/` is absent from `git ls-files`. The recording notes stay on the local disk only.
- [ ] All relative Markdown links resolve (the checker covers this).
- [ ] The README license section matches `LICENSE`.

## 5. External links (fill in last)

The public repository URL is https://github.com/xiaotongyuan/devpost_qnx_2026. It is already written into the clone commands in `tutorial/DEMO.md` and `tutorial/CODELAB.md`, and into `submission/DEVPOST.md`.

- [ ] `rg -n 'github.com' README.md tutorial submission` shows only that URL.
- [ ] The only remaining placeholder marker is the demo video URL: the word PLACEHOLDER followed by a colon, inside square brackets. List it with `rg 'PLACEHOLDER' README.md tutorial submission` and replace it in `README.md` and `submission/DEVPOST.md`.
- [ ] any other external link named in `submission/DEVPOST.md`

Then run `python3 scripts/check_public_repo.py --strict` once more.

## 6. Publish

- [ ] Repository root is this directory (`qnx-vnpu-gen/`) and it is what is pushed to https://github.com/xiaotongyuan/devpost_qnx_2026. `python3 scripts/check_public_repo.py` warns when git's top-level is a parent repository. `--strict` requires this directory to be the repository root.
- [ ] Repository visibility is public and the default branch shows the README.
- [ ] A fresh browser session can open the repository and the video without signing in.
