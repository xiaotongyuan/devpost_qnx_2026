#!/usr/bin/env python3
"""Pre-publication hygiene check for the QNX-vNPU-Gen public tree.

Standard library only. It never modifies files. Run from anywhere:

    python3 scripts/check_public_repo.py            # errors fail, warnings print
    python3 scripts/check_public_repo.py --strict   # unresolved [PLACEHOLDER: ...] markers also fail
    python3 scripts/check_public_repo.py --all-files  # scan the disk instead of git candidates

What it checks
  1. Candidate files (git tracked + untracked-but-not-ignored) contain no binaries,
     IFS images, objects, libraries, caches, or QNX license/SDP material.
  2. Text files contain no absolute workspace paths, home directories, QNX license
     paths, private keys, assistant/model brand names, or repair-process wording.
  3. Required public files exist.
  4. .gitignore ignores proprietary and build artifacts, and does not ignore
     the committed generated evidence (chips/*/generated/manifest.json and
     qemu/device/generated/vnpu_<chip>.c / vnpu_<chip>_hw_defs.h).
  5. Git's top-level is this project. A parent repository is a warning, and
     an error under --strict. An independent repository rooted here passes.
  6. Every relative Markdown link (and #anchor) resolves.

It deliberately does not ban non-ASCII text in general.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_FILES = [
    "README.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "PUBLIC_RELEASE_CHECKLIST.md",
    ".gitignore",
    "scripts/check_public_repo.py",
    "scripts/run_demo.sh",
    "tutorial/README.md",
    "tutorial/DEMO.md",
    "tutorial/CODELAB.md",
    "tutorial/AUTHORING.md",
    "submission/DEVPOST.md",
    "submission/JUDGING_GUIDE.md",
    "chips/h20_lite/spec.json",
    "chips/h20_lite/recipe.json",
    "chips/tiny_mlp/spec.json",
    "chips/tiny_mlp/recipe.json",
    "tools/gen_vchip.py",
    "tools/schema.py",
    "tools/recipe.py",
    "qnx/driver/core/vnpu_resmgr.c",
    "qnx/driver/core/vnpu_engine.c",
    "qnx/driver/core/vnpu_backend.h",
    "qnx/lib/libvnpu.h",
    "qnx/lib/libvnpu.c",
    "tests/PLAN.md",
    "tests/generator/test_schema.py",
    "tests/qnx/test_l3.py",
]

# Paths that must be ignored by .gitignore (checked with `git check-ignore`).
# chips/*/generated/ keeps only manifest.json; stray legacy headers stay out.
MUST_BE_IGNORED = [
    "chips/h20_lite/generated/hw_defs.h",
    "chips/h20_lite/generated/drv_defs.h",
    "qnx/image/qnx800.ifs",
    "qnx/image/vnpu-client",
    "qnx/lib/libvnpu.a",
    "qnx/lib/libvnpu.o",
    "qnxsdp-8.0.6/qnxsdp-env.sh",
    "qemu-8.2.2/build/qemu-system-x86_64",
    "tools/__pycache__/x.cpython-312.pyc",
    "demo/out/session.log",
    "demo/DEMO_RUNBOOK.md",
    "demo/VIDEO_SCRIPT.md",
]

# Fresh clones must contain these generated files, so gitignore must not hide them.
MUST_NOT_BE_IGNORED = [
    "chips/h20_lite/generated/manifest.json",
    "chips/tiny_mlp/generated/manifest.json",
    "qemu/device/generated/vnpu_h20_lite.c",
    "qemu/device/generated/vnpu_h20_lite_hw_defs.h",
    "qemu/device/generated/vnpu_tiny_mlp.c",
    "qemu/device/generated/vnpu_tiny_mlp_hw_defs.h",
    "tests/generator/golden/h20_lite/vnpu_h20_lite_hw_defs.h",
    "tests/generator/golden/tiny_mlp/vnpu_tiny_mlp_hw_defs.h",
]

BAD_SUFFIXES = {
    ".o", ".obj", ".a", ".so", ".dll", ".dylib", ".exe", ".elf", ".ifs", ".img",
    ".iso", ".bin", ".qcow2", ".pyc", ".pyo", ".sym", ".lic", ".lck", ".mp4",
    ".mov", ".mkv", ".webm",
}
BAD_NAME_PARTS = ("qnxsdp", "qnx-sdp", "licenses")
BAD_DIR_PARTS = {"__pycache__", ".qnx", "qemu-8.2.2", "build"}
# Binary-looking files with these suffixes are fine (documentation images).
ALLOWED_BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_BYTES = 2 * 1024 * 1024

# Patterns are assembled from fragments so this file does not match itself.
_ABS_PATH_PATTERNS = [
    (re.compile(r"(?<![\w.~$])/pr" r"oj/\S+"), "absolute workspace path"),
    (re.compile(r"(?<![\w.~$])/ho" r"me/[A-Za-z0-9_.-]+"), "home directory path"),
    (re.compile(r"(?<![\w.~$])/Us" r"ers/[A-Za-z0-9_.-]+"), "home directory path"),
    (re.compile(r"(?<![\w.~$])/mn" r"t/[a-z]/"), "mounted Windows drive path"),
    (re.compile(r"[A-Za-z]:\\Us" r"ers\\", re.I), "Windows user path"),
    (re.compile(r"(?<![\w.~$])/ro" r"ot/"), "root home path"),
    (re.compile(r"\.qnx/li" r"cense", re.I), "QNX license path"),
    (re.compile(r"licenses\.l" r"ck", re.I), "QNX license lock file"),
    (re.compile(r"BEGIN [A-Z ]*PRIV" r"ATE KEY"), "private key material"),
]

_BRAND_WORDS = [
    r"\bgr" r"ok\b",
    r"\bgem" r"ini\b",
    r"chat" r"gpt",
    r"\bgpt-?\d",
    r"open" r"ai\b",
    r"anthro" r"pic",
    r"\bcla" r"ude\b",
    r"\bl" r"lm\b",
    r"\bl" r"lms\b",
    r"co" r"pilot",
    r"large lang" r"uage model",
    r"\bAI[- ](?:generated|written|assisted)\b",
    r"as an A" r"I\b",
]
_PROCESS_WORDS = [
    r"\bdr" r"aft\b",
    r"\bW" r"IP\b",
    r"fix(?:ed|ing)? (?:it )?(?:again|repeatedly)",
    r"repeated(?:ly)? (?:fix|repair|patch)",
    r"fix attempt",
    r"attempt #?\d+",
    r"vibe[- ]cod",
    "\u4fee\u590d",  # repair
    "\u8349\u7a3f",  # draft
    "\u53cd\u590d",  # repeatedly
    "\u5927\u6a21\u578b",  # large model
]
BRAND_RE = re.compile("|".join(_BRAND_WORDS), re.I)
PROCESS_RE = re.compile("|".join(_PROCESS_WORDS), re.I)
# Final external links are written as "[PLACEHOLDER: what goes here]" in the docs.
PLACEHOLDER_RE = re.compile(r"\[PLACEHOLDER:")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

FENCE_RE = re.compile(r"^\s*(```|~~~)")
INLINE_LINK_RE = re.compile(r"(?<!\\)!?\[[^\]\n]*\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
REF_LINK_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(\S+)")
HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


def git(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
        )
    except OSError:
        return None


def candidate_files(all_files: bool, report: Report) -> list[Path]:
    if not all_files:
        proc = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        if proc is not None and proc.returncode == 0:
            names = sorted({n for n in proc.stdout.split("\0") if n})
            return [ROOT / n for n in names if (ROOT / n).is_file()]
        report.warn("git is unavailable here; scanning every file on disk instead")
    files = [
        p
        for p in ROOT.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(ROOT).parts
    ]
    return sorted(files)


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\0" in fh.read(8192)
    except OSError:
        return False


def check_artifacts(files: list[Path], report: Report) -> None:
    for path in files:
        name = rel(path)
        parts = path.relative_to(ROOT).parts
        suffix = path.suffix.lower()
        if suffix in BAD_SUFFIXES:
            report.error(f"{name}: forbidden artifact type '{suffix}'")
        if any(part in BAD_DIR_PARTS for part in parts[:-1]):
            report.error(f"{name}: lives in a forbidden directory")
        lowered = parts[-1].lower()
        if any(bad in lowered for bad in BAD_NAME_PARTS) or any(
            bad in part.lower() for part in parts[:-1] for bad in BAD_NAME_PARTS
        ):
            report.error(f"{name}: looks like QNX SDP or license material")
        if suffix not in ALLOWED_BINARY_SUFFIXES and looks_binary(path):
            report.error(f"{name}: binary content")
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > MAX_BYTES and suffix not in ALLOWED_BINARY_SUFFIXES:
            report.error(f"{name}: {size} bytes exceeds the {MAX_BYTES}-byte limit")


def read_text(path: Path) -> str | None:
    if path.suffix.lower() in ALLOWED_BINARY_SUFFIXES or looks_binary(path):
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def check_text(files: list[Path], report: Report, strict: bool) -> None:
    checker = Path(__file__).resolve()
    for path in files:
        text = read_text(path)
        if text is None:
            continue
        name = rel(path)
        is_checker = path.resolve() == checker
        for lineno, line in enumerate(text.splitlines(), 1):
            for regex, label in _ABS_PATH_PATTERNS:
                if regex.search(line):
                    report.error(f"{name}:{lineno}: {label}")
            if not is_checker:
                match = BRAND_RE.search(line)
                if match:
                    report.error(f"{name}:{lineno}: assistant/model brand name '{match.group(0)}'")
                match = PROCESS_RE.search(line)
                if match:
                    report.error(f"{name}:{lineno}: repair-process wording '{match.group(0)}'")
            if EMAIL_RE.search(line) and "noreply" not in line:
                report.warn(f"{name}:{lineno}: email address (personal information?)")
            if PLACEHOLDER_RE.search(line) and not is_checker:
                msg = f"{name}:{lineno}: unresolved [PLACEHOLDER: ...] marker"
                (report.error if strict else report.warn)(msg)


def check_required(report: Report) -> None:
    for name in REQUIRED_FILES:
        if not (ROOT / name).is_file():
            report.error(f"missing required public file: {name}")


def _ignore_status(name: str) -> subprocess.CompletedProcess | None:
    return git("check-ignore", "-q", "--no-index", name)


def check_gitignore(report: Report) -> None:
    for name in MUST_BE_IGNORED:
        proc = _ignore_status(name)
        if proc is None:
            report.warn("git is unavailable; skipped .gitignore verification")
            return
        if proc.returncode == 128:
            report.warn("not inside a git work tree; skipped .gitignore verification")
            return
        if proc.returncode != 0:
            report.error(f".gitignore does not ignore {name}")
    for name in MUST_NOT_BE_IGNORED:
        proc = _ignore_status(name)
        if proc is None or proc.returncode == 128:
            return
        if proc.returncode == 0:
            report.error(
                f".gitignore ignores {name}, but a fresh clone needs that generated file"
            )


def check_git_toplevel(report: Report, strict: bool) -> None:
    """This tree must be its own git root before it is published.

    A parent checkout hides the difference between this project and the
    surrounding workspace. Do not git init inside that parent checkout.
    """
    proc = git("rev-parse", "--show-toplevel")
    if proc is None:
        report.warn("git is unavailable; cannot confirm this tree is its own repository")
        return
    if proc.returncode != 0:
        message = (
            "not a git repository. Publish from an independent repository "
            "whose root is this project"
        )
        (report.error if strict else report.warn)(message)
        return
    top = Path(proc.stdout.strip()).resolve()
    if top == ROOT.resolve():
        return
    message = (
        "git top-level is a parent repository, not this project directory. "
        "An independent publication repo must have this tree as its root; "
        "do not git init inside the parent checkout"
    )
    (report.error if strict else report.warn)(message)


def github_slug(heading: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = text.replace("`", "").replace("*", "")
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def markdown_lines(text: str):
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            yield lineno, line


def anchors_of(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if path in cache:
        return cache[path]
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    text = path.read_text(encoding="utf-8")
    for _, line in markdown_lines(text):
        match = HEADING_RE.match(line)
        if not match:
            continue
        slug = github_slug(match.group(2))
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    cache[path] = anchors
    return anchors


def check_markdown_links(files: list[Path], report: Report) -> None:
    cache: dict[Path, set[str]] = {}
    for path in files:
        if path.suffix.lower() != ".md":
            continue
        text = read_text(path)
        if text is None:
            continue
        name = rel(path)
        for lineno, line in markdown_lines(text):
            targets = [m.group(1) for m in INLINE_LINK_RE.finditer(line)]
            ref = REF_LINK_RE.match(line)
            if ref:
                targets.append(ref.group(1))
            for target in targets:
                target = target.strip("<>")
                if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
                    continue  # http(s), mailto, ...
                base, _, fragment = target.partition("#")
                base = unquote(base.split("?", 1)[0])
                dest = path if base == "" else (path.parent / base).resolve()
                try:
                    dest.relative_to(ROOT)
                except ValueError:
                    report.error(f"{name}:{lineno}: link leaves the repository: {target}")
                    continue
                if base and not dest.exists():
                    report.error(f"{name}:{lineno}: broken link target: {target}")
                    continue
                if fragment and dest.is_file() and dest.suffix.lower() == ".md":
                    if unquote(fragment).lower() not in anchors_of(dest, cache):
                        report.error(f"{name}:{lineno}: missing anchor: {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--strict", action="store_true",
                        help="treat unresolved [PLACEHOLDER: ...] markers as errors (use before publishing)")
    parser.add_argument("--all-files", action="store_true",
                        help="scan every file on disk instead of git candidates")
    args = parser.parse_args()

    report = Report()
    files = candidate_files(args.all_files, report)
    print(f"[check_public_repo] root: {ROOT.name}/  candidate files: {len(files)}")

    check_required(report)
    check_artifacts(files, report)
    check_text(files, report, args.strict)
    check_gitignore(report)
    check_git_toplevel(report, args.strict)
    check_markdown_links(files, report)

    for msg in report.warnings:
        print(f"WARN  {msg}")
    for msg in report.errors:
        print(f"ERROR {msg}")
    if report.errors:
        print(f"[check_public_repo] FAILED: {len(report.errors)} error(s), "
              f"{len(report.warnings)} warning(s)")
        return 1
    print(f"[check_public_repo] OK ({len(report.warnings)} warning(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
