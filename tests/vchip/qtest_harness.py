#!/usr/bin/env python3
"""Launch a qtest-enabled QEMU and talk PCI config + MMIO. No guest OS."""

from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path

DEFINE_RE = re.compile(r"^#define\s+(\S+)\s+(\S+)")

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_QEMU = Path(__file__).resolve().parents[3] / "qemu-8.2.2" / "build" / "qemu-system-x86_64"
HW_DEFS = ROOT / "qemu" / "device" / "generated" / "vnpu_h20_lite_hw_defs.h"

PCI_SLOT = 4
PCI_DEVFN = PCI_SLOT << 3
PCI_CF8 = 0xCF8
PCI_CFC = 0xCFC

PCI_VENDOR_ID = 0x00
PCI_COMMAND = 0x04
PCI_STATUS = 0x06
PCI_REVISION_ID = 0x08
PCI_BAR0 = 0x10
PCI_BAR1 = 0x14
PCI_BAR2 = 0x18
PCI_BAR3 = 0x1C
PCI_BAR4 = 0x20
PCI_BAR5 = 0x24
PCI_ROM = 0x30
PCI_CAPABILITY_LIST = 0x34

PCI_COMMAND_MEMORY = 0x2
PCI_COMMAND_MASTER = 0x4
PCI_STATUS_CAP_LIST = 0x10

PCI_CAP_ID_MSI = 0x05
PCI_MSI_FLAGS = 0x02
PCI_MSI_FLAGS_ENABLE = 0x0001
PCI_MSI_FLAGS_QMASK = 0x000E
PCI_MSI_FLAGS_64BIT = 0x0080
PCI_MSI_ADDRESS_LO = 0x04
PCI_MSI_ADDRESS_HI = 0x08
PCI_MSI_DATA_32 = 0x08
PCI_MSI_DATA_64 = 0x0C

# 32-bit non-prefetch hole; 64-bit prefetch above 4 GiB, 64 MiB aligned.
BAR0_BASE = 0xFD000000
BAR2_BASE = 0x100000000

# Guest RAM address used as an MSI write target in qtest (q35 defaults to 128 MiB RAM).
MSI_TEST_ADDR = 0x10000
MSI_TEST_DATA = 0x1234

DESCRIPTOR_STRUCT = struct.Struct("<IHHIIIIII")

REG_DEFAULTS = {
    0x00: 0x20260820,
    0x04: 0x010005DC,
    0x08: 0x00000000,
    0x0C: 0x00000000,
    0x24: 0x00000000,
    0x28: 0x00000000,
    0x2C: 0x00000000,
    0x30: 0x00000000,
}


def pack_descriptor(
    magic: int,
    version: int,
    size: int,
    opcode: int,
    src_a: int = 0,
    src_b: int = 0,
    dst: int = 0,
    length: int = 0,
    flags: int = 0,
) -> bytes:
    return DESCRIPTOR_STRUCT.pack(
        magic & 0xFFFFFFFF,
        version & 0xFFFF,
        size & 0xFFFF,
        opcode & 0xFFFFFFFF,
        src_a & 0xFFFFFFFF,
        src_b & 0xFFFFFFFF,
        dst & 0xFFFFFFFF,
        length & 0xFFFFFFFF,
        flags & 0xFFFFFFFF,
    )


def load_defs(path: Path | None = None) -> dict[str, int]:
    text = (path or HW_DEFS).read_text(encoding="utf-8")
    out: dict[str, int] = {}
    for line in text.splitlines():
        m = DEFINE_RE.match(line)
        if not m:
            continue
        raw = m.group(2).rstrip("uUlL")
        try:
            out[m.group(1)] = int(raw, 0)
        except ValueError:
            pass
    return out


def parse_ok(resp: str) -> int | None:
    line = resp.strip()
    if line.startswith("IRQ "):
        return None
    if line.startswith("FAIL"):
        raise RuntimeError(line)
    if not line.startswith("OK"):
        raise RuntimeError(f"bad qtest reply: {resp!r}")
    parts = line.split()
    if len(parts) == 1:
        return None
    return int(parts[1], 0)


class Qmp:
    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._file = sock.makefile("rw", buffering=1)
        greeting = self._file.readline()
        if "QMP" not in greeting:
            raise RuntimeError(f"no QMP greeting: {greeting!r}")
        self.cmd("qmp_capabilities")

    def cmd(self, execute: str, **args) -> dict:
        msg: dict = {"execute": execute}
        if args:
            msg["arguments"] = args
        self._file.write(json.dumps(msg) + "\n")
        self._file.flush()
        while True:
            line = self._file.readline()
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
            self._file.close()
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class VnpuQtest:
    def __init__(
        self,
        qemu: Path | None = None,
        device: str = "vnpu-pci",
        defs_path: Path | None = None,
        device_props: dict[str, int | str] | None = None,
    ):
        env = os.environ.get("QEMU")
        self.qemu = Path(env) if env else (qemu or DEFAULT_QEMU)
        if not self.qemu.is_file():
            raise FileNotFoundError(
                f"QEMU not found at {self.qemu}. Set QEMU= to qemu-system-x86_64."
            )
        self.device = device
        self.device_props = dict(device_props or {})
        self.defs = load_defs(defs_path)
        self.tmpdir = Path(tempfile.mkdtemp(prefix="vnpu-qtest-"))
        self.qtest_path = self.tmpdir / "qtest.sock"
        self.qmp_path = self.tmpdir / "qmp.sock"
        self.log_path = self.tmpdir / "qemu.log"
        self._log = self.log_path.open("wb")
        self._qtest_listen = self._listen(self.qtest_path)
        self._qmp_listen = self._listen(self.qmp_path)
        self.proc: subprocess.Popen | None = None
        self._qtest: socket.socket | None = None
        self._qtest_file = None
        self.qmp: Qmp | None = None
        self._start_qemu()

    @staticmethod
    def _listen(path: Path) -> socket.socket:
        if path.exists():
            path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(path))
        sock.listen(1)
        sock.settimeout(15)
        return sock

    def _start_qemu(self) -> None:
        dev_arg = f"{self.device},id=vnpu0,addr={PCI_SLOT:02x}.0"
        for key, value in self.device_props.items():
            dev_arg += f",{key}={value}"
        args = [
            str(self.qemu),
            "-machine",
            "q35",
            "-accel",
            "qtest",
            "-display",
            "none",
            "-audio",
            "none",
            "-qtest",
            f"unix:{self.qtest_path}",
            "-qtest-log",
            "/dev/null",
            "-chardev",
            f"socket,path={self.qmp_path},id=char0",
            "-mon",
            "chardev=char0,mode=control",
            "-device",
            dev_arg,
        ]
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            self._qtest = self._qtest_listen.accept()[0]
            self._qtest.settimeout(10)
            self._qtest_file = self._qtest.makefile("rwb", buffering=0)
            qmp_sock = self._qmp_listen.accept()[0]
            qmp_sock.settimeout(10)
            self.qmp = Qmp(qmp_sock)
        except Exception:
            self.close()
            raise
        finally:
            self._qtest_listen.close()
            self._qmp_listen.close()
            try:
                self.qtest_path.unlink()
                self.qmp_path.unlink()
            except OSError:
                pass

    def qtest(self, cmd: str) -> str:
        assert self._qtest_file is not None
        self._qtest_file.write((cmd + "\n").encode("utf-8"))
        while True:
            raw = self._qtest_file.readline()
            if not raw:
                extra = self.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"qtest EOF on {cmd!r}\n{extra}")
            line = raw.decode("utf-8", errors="replace")
            if line.startswith("IRQ "):
                continue
            return line

    def qtest_ok(self, cmd: str) -> int | None:
        return parse_ok(self.qtest(cmd))

    def clock_step(self, ns: int | None = None) -> int:
        cmd = "clock_step" if ns is None else f"clock_step {int(ns)}"
        v = self.qtest_ok(cmd)
        assert v is not None
        return v

    def clock_set(self, ns: int) -> int:
        v = self.qtest_ok(f"clock_set {int(ns)}")
        assert v is not None
        return v

    def outw(self, addr: int, value: int) -> None:
        self.qtest_ok(f"outw 0x{addr:x} 0x{value & 0xFFFF:x}")

    def outl(self, addr: int, value: int) -> None:
        self.qtest_ok(f"outl 0x{addr:x} 0x{value & 0xFFFFFFFF:x}")

    def inb(self, addr: int) -> int:
        v = self.qtest_ok(f"inb 0x{addr:x}")
        assert v is not None
        return v & 0xFF

    def inw(self, addr: int) -> int:
        v = self.qtest_ok(f"inw 0x{addr:x}")
        assert v is not None
        return v & 0xFFFF

    def inl(self, addr: int) -> int:
        v = self.qtest_ok(f"inl 0x{addr:x}")
        assert v is not None
        return v & 0xFFFFFFFF

    def readb(self, addr: int) -> int:
        v = self.qtest_ok(f"readb 0x{addr:x}")
        assert v is not None
        return v & 0xFF

    def readw(self, addr: int) -> int:
        v = self.qtest_ok(f"readw 0x{addr:x}")
        assert v is not None
        return v & 0xFFFF

    def readl(self, addr: int) -> int:
        v = self.qtest_ok(f"readl 0x{addr:x}")
        assert v is not None
        return v & 0xFFFFFFFF

    def readq(self, addr: int) -> int:
        v = self.qtest_ok(f"readq 0x{addr:x}")
        assert v is not None
        return v & 0xFFFFFFFFFFFFFFFF

    def writeb(self, addr: int, value: int) -> None:
        self.qtest_ok(f"writeb 0x{addr:x} 0x{value:x}")

    def writew(self, addr: int, value: int) -> None:
        self.qtest_ok(f"writew 0x{addr:x} 0x{value:x}")

    def writel(self, addr: int, value: int) -> None:
        self.qtest_ok(f"writel 0x{addr:x} 0x{value:x}")

    def writeq(self, addr: int, value: int) -> None:
        self.qtest_ok(f"writeq 0x{addr:x} 0x{value:x}")

    def _cf8(self, offset: int) -> None:
        self.outl(PCI_CF8, 0x80000000 | (PCI_DEVFN << 8) | (offset & 0xFC))

    def config_readb(self, offset: int) -> int:
        self._cf8(offset)
        return self.inb(PCI_CFC + (offset & 3))

    def config_readw(self, offset: int) -> int:
        self._cf8(offset)
        return self.inw(PCI_CFC + (offset & 3))

    def config_readl(self, offset: int) -> int:
        self._cf8(offset)
        return self.inl(PCI_CFC)

    def config_writew(self, offset: int, value: int) -> None:
        self._cf8(offset)
        self.outw(PCI_CFC + (offset & 3), value)

    def config_writel(self, offset: int, value: int) -> None:
        self._cf8(offset)
        self.outl(PCI_CFC, value)

    def pci_command(self) -> int:
        return self.config_readw(PCI_COMMAND)

    def set_mse(self, enable: bool) -> None:
        cmd = self.pci_command()
        if enable:
            cmd |= PCI_COMMAND_MEMORY
        else:
            cmd &= ~PCI_COMMAND_MEMORY
        self.config_writew(PCI_COMMAND, cmd)

    def set_bme(self, enable: bool) -> None:
        cmd = self.pci_command()
        if enable:
            cmd |= PCI_COMMAND_MASTER
        else:
            cmd &= ~PCI_COMMAND_MASTER
        self.config_writew(PCI_COMMAND, cmd)

    def find_capability(self, cap_id: int) -> int | None:
        status = self.config_readw(PCI_STATUS)
        if not (status & PCI_STATUS_CAP_LIST):
            return None
        ptr = self.config_readb(PCI_CAPABILITY_LIST) & 0xFC
        seen: set[int] = set()
        while ptr and ptr not in seen:
            seen.add(ptr)
            if self.config_readb(ptr) == cap_id:
                return ptr
            ptr = self.config_readb(ptr + 1) & 0xFC
        return None

    def configure_msi(
        self,
        addr: int = MSI_TEST_ADDR,
        data: int = MSI_TEST_DATA,
        enable: bool = True,
    ) -> int:
        cap = self.find_capability(PCI_CAP_ID_MSI)
        if cap is None:
            raise RuntimeError("MSI capability not found")
        flags = self.config_readw(cap + PCI_MSI_FLAGS)
        is_64 = bool(flags & PCI_MSI_FLAGS_64BIT)
        self.config_writel(cap + PCI_MSI_ADDRESS_LO, addr & 0xFFFFFFFF)
        if is_64:
            self.config_writel(cap + PCI_MSI_ADDRESS_HI, (addr >> 32) & 0xFFFFFFFF)
            self.config_writew(cap + PCI_MSI_DATA_64, data & 0xFFFF)
        else:
            self.config_writew(cap + PCI_MSI_DATA_32, data & 0xFFFF)
        if enable:
            flags |= PCI_MSI_FLAGS_ENABLE
        else:
            flags &= ~PCI_MSI_FLAGS_ENABLE
        self.config_writew(cap + PCI_MSI_FLAGS, flags)
        return cap

    def set_msi_enable(self, enable: bool) -> int:
        cap = self.find_capability(PCI_CAP_ID_MSI)
        if cap is None:
            raise RuntimeError("MSI capability not found")
        flags = self.config_readw(cap + PCI_MSI_FLAGS)
        if enable:
            flags |= PCI_MSI_FLAGS_ENABLE
        else:
            flags &= ~PCI_MSI_FLAGS_ENABLE
        self.config_writew(cap + PCI_MSI_FLAGS, flags)
        return cap

    def clear_msi_mailbox(self, addr: int = MSI_TEST_ADDR) -> None:
        self.writel(addr, 0)

    def read_msi_mailbox(self, addr: int = MSI_TEST_ADDR) -> int:
        return self.readl(addr)

    def program_bars(self) -> None:
        self.config_writel(PCI_BAR0, BAR0_BASE)
        self.config_writel(PCI_BAR2, BAR2_BASE & 0xFFFFFFFF)
        self.config_writel(PCI_BAR3, BAR2_BASE >> 32)
        self.set_mse(True)

    def system_reset(self) -> None:
        assert self.qmp is not None
        self.qmp.cmd("system_reset")
        time.sleep(0.05)
        self.program_bars()

    def bar0(self, off: int) -> int:
        return BAR0_BASE + off

    def bar2(self, off: int) -> int:
        return BAR2_BASE + off

    def write_bar2_bytes(self, off: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.writeb(self.bar2(off + i), b)

    def read_bar2_bytes(self, off: int, length: int) -> bytes:
        return bytes(self.readb(self.bar2(off + i)) for i in range(length))

    def reg_read(self, off: int) -> int:
        return self.readl(self.bar0(off))

    def reg_write(self, off: int, value: int) -> None:
        self.writel(self.bar0(off), value)

    def ctrl_reset(self) -> None:
        self.reg_write(
            self.defs["VNPU_H20_LITE_REG_CTRL_OFFSET"],
            self.defs["VNPU_H20_LITE_CTRL_RESET_BITMASK"],
        )

    def start(self, extra: int = 0) -> None:
        self.reg_write(
            self.defs["VNPU_H20_LITE_REG_CTRL_OFFSET"],
            self.defs["VNPU_H20_LITE_CTRL_START_BITMASK"] | extra,
        )

    def close(self) -> None:
        if self.qmp is not None:
            try:
                self.qmp.cmd("quit")
            except Exception:
                pass
            self.qmp.close()
            self.qmp = None
        if self._qtest_file is not None:
            try:
                self._qtest_file.close()
            except OSError:
                pass
            self._qtest_file = None
        if self._qtest is not None:
            try:
                self._qtest.close()
            except OSError:
                pass
            self._qtest = None
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
        self.proc = None
        try:
            self._log.close()
        except OSError:
            pass
        try:
            os.rmdir(self.tmpdir)
        except OSError:
            pass
