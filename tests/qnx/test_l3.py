#!/usr/bin/env python3
"""L3: boot QNX IFS with both vNPU devices and check T-QNX-* on the serial log.

Environment:
  QNX_SDP                    QNX SDP root (default: ../qnxsdp-8.0.6 beside this repo)
  QEMU                       qemu-system-x86_64 with vnpu-pci and vnpu-tiny-mlp
  VNPU_L3_PRINT_LOG=1        print the full guest serial log after boot
  VNPU_L3_PRINT_MARKERS=1    print only the key demo markers from the guest log

The same switches are available as --print-log and --print-markers.
"""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORKSPACE = ROOT.parent


def _sdp_root() -> Path:
    raw = os.environ.get("QNX_SDP")
    if raw:
        return Path(raw).expanduser().resolve()
    return (WORKSPACE / "qnxsdp-8.0.6").resolve()


SDP = _sdp_root()
QEMU_DEFAULT = WORKSPACE / "qemu-8.2.2" / "build" / "qemu-system-x86_64"
IMAGE = ROOT / "qnx" / "image"
IFS = IMAGE / "qnx800.ifs"

def format_demo_markers(log: str) -> str:
    """Two chip sections for the recording.

    The guest log stays interleaved, and the driver still prefixes h20 with
    vnpu-pci (that is the QEMU device name). This view renames that prefix
    to vnpu-h20 and prints one chip at a time: probe, the four checked
    tasks, MSI or poll, shutdown, TEST PASSED.
    """
    lines = [ln.strip() for ln in log.splitlines()]

    def find(text: str) -> str | None:
        for line in lines:
            if line == text or line.startswith(text):
                return line
        return None

    def tasks(node: str) -> list[str]:
        prefix = f"task node={node} "
        return [line[len(prefix):] for line in lines if line.startswith(prefix)]

    def show(line: str | None) -> str | None:
        if line is None:
            return None
        return line.replace("vnpu-pci:", "vnpu-h20:", 1)

    h20_msi = show(find("vnpu-pci: MSI vector="))
    desc = find("H20 DESCRIPTOR MSI PASS")
    if h20_msi and desc:
        length = re.search(r"desc_len=\d+", desc)
        if length and length.group(0) not in h20_msi:
            h20_msi = f"{h20_msi} {length.group(0)}"

    def section(name: str, pci: str, probe: str, ready: str, node: str,
                interrupt: str | None, shutdown: str, passed: str) -> list[str]:
        out = [f"===== {name} ====="]
        if any(pci in line for line in lines):
            out.append(f"vid/did: {pci}")
        shown = show(find(probe))
        if shown:
            out.append(shown)
        shown = show(find(ready))
        if shown:
            out.append(shown)
        out.extend(f"{name}: task {body}" for body in tasks(node))
        if interrupt:
            out.append(interrupt)
        shown = show(find(shutdown))
        if shown:
            out.append(shown)
        if find(passed):
            out.append(f"{name}: TEST PASSED")
        return out

    h20 = section(
        "vnpu-h20",
        "1234/8020",
        "vnpu-pci: PROBE PASS",
        "vnpu-pci: /dev/vnpu0 ready",
        "/dev/vnpu0",
        h20_msi,
        "vnpu-pci: SHUTDOWN PASS",
        "TEST PASSED",
    )
    tiny = section(
        "vnpu-tiny-mlp",
        "1234/8030",
        "vnpu-tiny-mlp: PROBE PASS",
        "vnpu-tiny-mlp: /dev/vnpu_mlp0 ready",
        "/dev/vnpu_mlp0",
        find("vnpu-tiny-mlp: completion poll"),
        "vnpu-tiny-mlp: SHUTDOWN PASS",
        "MLP TEST PASSED",
    )
    parts: list[str] = []
    welcome = find("=== Welcome to QNX 8.0")
    if welcome:
        parts.append(welcome)
        parts.append("")
    parts.extend(h20 + [""] + tiny)
    if any(line == "L3 done" for line in lines):
        parts.extend(["", "L3 done"])
    return "\n".join(parts)


def print_guest_log(log: str) -> None:
    if os.environ.get("VNPU_L3_PRINT_LOG") == "1":
        print("\n===== QNX guest serial log =====")
        print(log)
        print("===== end of guest log =====")
    elif os.environ.get("VNPU_L3_PRINT_MARKERS") == "1":
        print("\n===== QNX guest key markers =====")
        print(format_demo_markers(log))
        print("===== end of markers =====")
    sys.stdout.flush()


def qemu_bin() -> Path:
    env = os.environ.get("QEMU")
    p = Path(env).expanduser().resolve() if env else QEMU_DEFAULT
    if not p.is_file():
        raise FileNotFoundError(f"QEMU not found: {p}")
    return p


def qnx_env() -> dict[str, str]:
    host = SDP / "host" / "linux" / "x86_64"
    env = os.environ.copy()
    env["QNX_HOST"] = str(host)
    env["QNX_TARGET"] = str(SDP / "target" / "qnx")
    env["QNX_CONFIGURATION"] = str(Path.home() / ".qnx")
    env["QNX_CONFIGURATION_EXCLUSIVE"] = env["QNX_CONFIGURATION"]
    env["PATH"] = str(host / "usr" / "bin") + os.pathsep + env.get("PATH", "")
    return env


def build_ifs() -> None:
    env = qnx_env()
    # Marker mode keeps a recording readable: build output is shown only on failure.
    quiet = os.environ.get("VNPU_L3_PRINT_MARKERS") == "1"
    steps = (
        (["make", "-C", str(ROOT / "qnx" / "driver")], None),
        (["mkifs", "-v", "qnx800_pci.build", str(IFS)], str(IMAGE)),
    )
    for cmd, cwd in steps:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE if quiet else None,
            stderr=subprocess.STDOUT if quiet else None,
            text=True,
        )
        if result.returncode != 0:
            if quiet and result.stdout:
                print(result.stdout)
            raise subprocess.CalledProcessError(result.returncode, cmd)


class Qmp:
    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._f = sock.makefile("rw", buffering=1)
        line = self._f.readline()
        if "QMP" not in line:
            raise RuntimeError(f"no QMP greeting: {line!r}")
        self.cmd("qmp_capabilities")

    def cmd(self, execute: str, **args) -> dict:
        msg: dict = {"execute": execute}
        if args:
            msg["arguments"] = args
        self._f.write(json.dumps(msg) + "\n")
        self._f.flush()
        while True:
            line = self._f.readline()
            if not line:
                raise RuntimeError("QMP EOF")
            obj = json.loads(line)
            if "event" in obj:
                continue
            if "error" in obj:
                raise RuntimeError(obj["error"])
            return obj

    def close(self) -> None:
        try:
            self._f.close()
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def kvm_usable() -> bool:
    kvm = "/dev/kvm"
    return os.path.exists(kvm) and os.access(kvm, os.R_OK | os.W_OK)


def qemu_cpu_args() -> list[str]:
    if kvm_usable():
        return ["-enable-kvm", "-cpu", "host"]
    return ["-cpu", "max"]


def _kill_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def read_stdout_until(proc: subprocess.Popen, timeout: float, stop: str) -> tuple[str, bool]:
    """Read stdout until *stop*, EOF, or *timeout* seconds.

    The deadline is real: a blocked readline cannot postpone it. On timeout
    the child is killed and the text already received is returned.
    """
    if proc.stdout is None:
        raise RuntimeError("stdout is not a pipe")
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    chunks: list[str] = []
    deadline = time.monotonic() + timeout
    timed_out = False
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            item = lines.get(timeout=remaining)
        except queue.Empty:
            timed_out = True
            break
        if item is None:
            break
        chunks.append(item)
        if stop in item:
            break
    if timed_out:
        _kill_proc(proc)
        while True:
            try:
                item = lines.get(timeout=1.0)
            except queue.Empty:
                break
            if item is None:
                break
            chunks.append(item)
    return "".join(chunks), timed_out


def boot_qnx(timeout: float = 120.0) -> str:
    build_ifs()
    tmp = Path(tempfile.mkdtemp(prefix="vnpu-l3-"))
    qmp_path = tmp / "qmp.sock"
    listen = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listen.bind(str(qmp_path))
    listen.listen(1)
    listen.settimeout(20)

    qemu = [
        str(qemu_bin()),
        "-machine",
        "q35",
        "-m",
        "1G",
        "-smp",
        "2",
        "-display",
        "none",
        "-serial",
        "stdio",
        "-monitor",
        "none",
        "-chardev",
        f"socket,path={qmp_path},id=char0",
        "-mon",
        "chardev=char0,mode=control",
        "-device",
        "vnpu-pci,id=vnpu0,addr=04.0",
        "-device",
        "vnpu-tiny-mlp,id=vnpu1,addr=05.0",
        "-kernel",
        str(IFS),
        "-no-reboot",
    ]
    qemu[3:3] = qemu_cpu_args()

    proc = subprocess.Popen(
        qemu,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    log = ""
    timed_out = False
    qmp = None
    try:
        conn = listen.accept()[0]
        conn.settimeout(10)
        qmp = Qmp(conn)
        log, timed_out = read_stdout_until(proc, timeout, "L3 done")
        if timed_out:
            raise TimeoutError("QNX boot timed out\n" + "".join(log.splitlines(True)[-80:]))
    finally:
        if qmp is not None:
            try:
                qmp.cmd("quit")
            except Exception:
                pass
            qmp.close()
        listen.close()
        _kill_proc(proc)
        if proc.stdout is not None:
            proc.stdout.close()
        try:
            qmp_path.unlink()
            tmp.rmdir()
        except OSError:
            pass
    return log


class TestQnxGuest(unittest.TestCase):
    log: str

    @classmethod
    def setUpClass(cls):
        if not SDP.is_dir():
            raise unittest.SkipTest(f"QNX SDP not at {SDP} (set QNX_SDP)")
        cls.log = boot_qnx()
        print_guest_log(cls.log)

    def test_t_qnx_01_pci_tool(self):
        self.assertIn("1234/8020", self.log)

    def line_count(self, line: str) -> int:
        """Whole-line occurrences (serial output may end lines with CRLF)."""
        return len(re.findall(rf"(?m)^{re.escape(line)}\r?$", self.log))

    def test_t_qnx_02_dev_vnpu0(self):
        # The resource manager's own line, printed after resmgr_attach succeeds.
        self.assertRegex(
            self.log,
            r"(?m)^vnpu-pci: /dev/vnpu0 ready contract=[0-9a-f]{64}\r?$",
        )
        # The init script's and the test binary's own echo of the same event.
        self.assertIn("T-QNX-02: /dev/vnpu0 ready", self.log)

    def test_t_qnx_03_dot_product(self):
        self.assertEqual(self.line_count("TEST PASSED"), 1)
        self.assertNotRegex(self.log, r"(?m)^TEST FAILED")

    def test_t_qnx_04_pci_tool_tiny_mlp(self):
        self.assertIn("1234/8030", self.log)

    def test_t_qnx_05_dev_vnpu_mlp0(self):
        self.assertRegex(
            self.log,
            r"(?m)^vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=[0-9a-f]{64}\r?$",
        )
        self.assertIn("T-QNX-05: /dev/vnpu_mlp0 ready", self.log)

    def test_t_qnx_06_tiny_mlp_submit_op(self):
        self.assertIn("MLP TEST PASSED", self.log)

    def test_t_qnx_07_same_generic_client_on_both_nodes(self):
        ops = "ops=NOP,INT8_DOT,RELU,MATMUL_4X4"
        self.assertIn(f"VNPU CLIENT PASS node=/dev/vnpu0 {ops}", self.log)
        self.assertIn(f"VNPU CLIENT PASS node=/dev/vnpu_mlp0 {ops}", self.log)
        self.assertEqual(self.log.count("VNPU CLIENT PASS"), 2)
        self.assertEqual(len(re.findall(r"status=0x1\b", self.log)), 2)
        self.assertNotRegex(self.log, r"status=0x(?:2|10|100)\b")

    def test_t_qnx_08_contract_ids_exposed(self):
        ids = re.findall(r"contract=([0-9a-f]{64})", self.log)
        self.assertGreaterEqual(len(ids), 4)
        self.assertGreaterEqual(len(set(ids)), 2)
        self.assertIn(
            "node=/dev/vnpu0 ops=NOP,INT8_DOT,RELU,MATMUL_4X4 caps=0xf ", self.log
        )
        self.assertIn(
            "node=/dev/vnpu_mlp0 ops=NOP,INT8_DOT,RELU,MATMUL_4X4 caps=0xf ",
            self.log,
        )

    def test_t_qnx_09_h20_descriptor_msi_and_tiny_poll(self):
        self.assertIn("UNSUPPORTED ENOTSUP NO-MMIO PASS", self.log)
        self.assertIn(
            "H20 DESCRIPTOR MSI PASS desc_off=0x3fff000 desc_len=32 irq_status=0x0",
            self.log,
        )
        self.assertRegex(self.log, r"vnpu-pci: MSI vector=\d+ attached")
        self.assertIn("TINY POLL PASS", self.log)
        self.assertIn("vnpu-tiny-mlp: completion poll", self.log)
        self.assertNotRegex(self.log, r"vnpu-tiny-mlp: MSI")

    def test_t_qnx_10_probe_and_shutdown_run_around_the_client(self):
        first_client = self.log.index("VNPU CLIENT PASS")
        last_client = self.log.rindex("VNPU CLIENT PASS")
        done = self.log.index("L3 done")
        for marker in ("vnpu-pci: PROBE PASS", "vnpu-tiny-mlp: PROBE PASS"):
            self.assertEqual(self.log.count(marker), 1)
            self.assertLess(self.log.index(marker), first_client)
        for marker in ("vnpu-pci: SHUTDOWN PASS", "vnpu-tiny-mlp: SHUTDOWN PASS"):
            self.assertEqual(self.log.count(marker), 1)
            self.assertGreater(self.log.index(marker), last_client)
            self.assertLess(self.log.index(marker), done)

    def test_t_qnx_12_h20_cancel_recovery(self):
        # Timeout, signal unblock, and client death each cancel the in-flight job.
        # The resource manager must quiesce the device (reset+init) every time.
        for marker in (
            r"H20 TIMEOUT RECOVERY PASS waited_ms=\d+",
            r"H20 UNBLOCK RECOVERY PASS interrupted_ms=\d+",
            r"H20 CLIENT-DEATH RECOVERY PASS",
            r"H20 RECOVERY ALL PASS",
        ):
            self.assertRegex(self.log, rf"(?m)^{marker}\r?$")
        self.assertEqual(self.line_count("H20 RECOVERY ALL PASS"), 1)
        self.assertNotIn("H20 RECOVERY TEST FAILED", self.log)
        # The driver's own markers: one per recovered cause. The death case is
        # an unblock or a close, whichever the kernel delivers first.
        self.assertEqual(self.log.count("vnpu-pci: RECOVERY PASS reason=timeout"), 1)
        self.assertGreaterEqual(
            self.log.count("vnpu-pci: RECOVERY PASS reason=unblock"), 1
        )
        reasons = re.findall(r"vnpu-pci: RECOVERY PASS reason=(\w+)", self.log)
        self.assertGreaterEqual(len(reasons), 3, reasons)
        self.assertLessEqual(set(reasons), {"timeout", "unblock", "close"})
        self.assertNotIn("RECOVERY FAIL", self.log)
        self.assertNotRegex(self.log, r"vnpu-tiny-mlp: RECOVERY")
        # Recovery happens before the generic clients, and they still pass
        # afterwards; shutdown still completes once.
        last_recovery = self.log.rindex("vnpu-pci: RECOVERY PASS")
        self.assertLess(
            self.log.index("H20 RECOVERY ALL PASS"), self.log.index("VNPU CLIENT PASS")
        )
        self.assertLess(last_recovery, self.log.index("VNPU CLIENT PASS"))
        self.assertEqual(self.log.count("vnpu-pci: SHUTDOWN PASS"), 1)

    def test_t_qnx_11_guest_ids_match_generated_manifests(self):
        guest_ids = set(re.findall(r"contract=([0-9a-f]{64})", self.log))
        for chip in ("h20_lite", "tiny_mlp"):
            manifest = ROOT / "chips" / chip / "generated" / "manifest.json"
            expected = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertIn(expected["combined_backend_id"], guest_ids, chip)


class TestDemoMarkers(unittest.TestCase):
    def test_sdp_relative_env_resolves_absolute(self):
        prev = os.environ.get("QNX_SDP")
        try:
            os.environ["QNX_SDP"] = "../qnxsdp-8.0.6"
            path = _sdp_root()
            self.assertTrue(path.is_absolute(), path)
        finally:
            if prev is None:
                os.environ.pop("QNX_SDP", None)
            else:
                os.environ["QNX_SDP"] = prev

    def test_two_chip_sections_in_lifecycle_order(self):
        log = "\n".join([
            "=== Welcome to QNX 8.0 Virtual NPU Testbed ===",
            "\tvid/did: 1234/8020",
            "\tvid/did: 1234/8030",
            "vnpu-pci: PROBE PASS",
            "vnpu-pci: MSI vector=256 attached",
            "vnpu-pci: /dev/vnpu0 ready contract=ab",
            "vnpu-tiny-mlp: PROBE PASS",
            "vnpu-tiny-mlp: completion poll",
            "vnpu-tiny-mlp: /dev/vnpu_mlp0 ready contract=cd",
            "H20 DESCRIPTOR MSI PASS desc_off=0x3fff000 desc_len=32 irq_status=0x0",
            "TEST PASSED",
            "task node=/dev/vnpu0 NOP",
            "task node=/dev/vnpu0 INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10",
            "task node=/dev/vnpu_mlp0 NOP",
            "task node=/dev/vnpu_mlp0 INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10",
            "MLP TEST PASSED",
            "vnpu-pci: SHUTDOWN PASS",
            "vnpu-tiny-mlp: SHUTDOWN PASS",
            "L3 done",
        ])
        text = format_demo_markers(log)
        h20 = text.index("===== vnpu-h20 =====")
        tiny = text.index("===== vnpu-tiny-mlp =====")
        self.assertLess(text.index("=== Welcome to QNX 8.0 Virtual NPU Testbed ==="), h20)
        self.assertLess(h20, tiny)
        self.assertNotIn("vnpu-pci:", text)
        for name, later in (
            ("===== vnpu-h20 =====", "vid/did: 1234/8020"),
            ("vid/did: 1234/8020", "vnpu-h20: PROBE PASS"),
            ("vnpu-h20: PROBE PASS", "vnpu-h20: /dev/vnpu0 ready contract=ab"),
            ("vnpu-h20: /dev/vnpu0 ready contract=ab", "vnpu-h20: task NOP"),
            ("vnpu-h20: task NOP", "vnpu-h20: task INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10"),
            ("vnpu-h20: task INT8_DOT [1,2,3,4] dot [1,1,1,1] = 10",
             "vnpu-h20: MSI vector=256 attached desc_len=32"),
            ("vnpu-h20: MSI vector=256 attached desc_len=32", "vnpu-h20: SHUTDOWN PASS"),
            ("vnpu-h20: SHUTDOWN PASS", "vnpu-h20: TEST PASSED"),
            ("===== vnpu-tiny-mlp =====", "vnpu-tiny-mlp: task NOP"),
            ("vnpu-tiny-mlp: completion poll", "vnpu-tiny-mlp: SHUTDOWN PASS"),
            ("vnpu-tiny-mlp: SHUTDOWN PASS", "vnpu-tiny-mlp: TEST PASSED"),
        ):
            self.assertLess(text.index(name), text.index(later), (name, later))
        self.assertLess(text.index("vnpu-h20: TEST PASSED"), tiny)
        self.assertNotIn("task node=", text)


def main() -> None:
    argv = [sys.argv[0]]
    for arg in sys.argv[1:]:
        if arg == "--print-log":
            os.environ["VNPU_L3_PRINT_LOG"] = "1"
        elif arg == "--print-markers":
            os.environ["VNPU_L3_PRINT_MARKERS"] = "1"
        else:
            argv.append(arg)
    unittest.main(argv=argv, verbosity=2)


if __name__ == "__main__":
    main()
