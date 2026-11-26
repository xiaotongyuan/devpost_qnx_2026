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
SDP = Path(os.environ.get("QNX_SDP") or WORKSPACE / "qnxsdp-8.0.6")
QEMU_DEFAULT = WORKSPACE / "qemu-8.2.2" / "build" / "qemu-system-x86_64"
IMAGE = ROOT / "qnx" / "image"
IFS = IMAGE / "qnx800.ifs"

# Lines worth showing in a recording; the unittest assertions use the full log.
DEMO_MARKERS = (
    "1234/8020",
    "1234/8030",
    "PROBE PASS",
    "ready contract=",
    "TEST PASSED",
    "UNSUPPORTED ENOTSUP NO-MMIO PASS",
    "H20 DESCRIPTOR MSI PASS",
    "TINY POLL PASS",
    "MSI vector=",
    "completion poll",
    "VNPU CLIENT PASS",
    "RECOVERY PASS",
    "RECOVERY ALL PASS",
    "SHUTDOWN PASS",
    "L3 done",
)


def print_guest_log(log: str) -> None:
    if os.environ.get("VNPU_L3_PRINT_LOG") == "1":
        print("\n===== QNX guest serial log =====")
        print(log)
        print("===== end of guest log =====")
    elif os.environ.get("VNPU_L3_PRINT_MARKERS") == "1":
        print("\n===== QNX guest key markers =====")
        for line in log.splitlines():
            if any(marker in line for marker in DEMO_MARKERS):
                print(line.rstrip())
        print("===== end of markers =====")
    sys.stdout.flush()


def qemu_bin() -> Path:
    env = os.environ.get("QEMU")
    p = Path(env) if env else QEMU_DEFAULT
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
