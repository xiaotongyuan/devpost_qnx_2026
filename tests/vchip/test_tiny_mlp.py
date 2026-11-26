#!/usr/bin/env python3
"""L2: vnpu-tiny-mlp over qtest. Heterogeneous offsets, bits, and kernels."""

from __future__ import annotations

import unittest
from pathlib import Path

from qtest_harness import PCI_VENDOR_ID, VnpuQtest

ROOT = Path(__file__).resolve().parents[2]
DEFS = ROOT / "qemu" / "device" / "generated" / "vnpu_tiny_mlp_hw_defs.h"

BAR2_SIZE = 4 * 1024 * 1024
ALL_FF32 = 0xFFFFFFFF


class TestTinyMlp(unittest.TestCase):
    q: VnpuQtest

    @classmethod
    def setUpClass(cls):
        cls.q = VnpuQtest(device="vnpu-tiny-mlp", defs_path=DEFS)
        cls.d = cls.q.defs

    @classmethod
    def tearDownClass(cls):
        cls.q.close()

    def setUp(self):
        self.q.system_reset()

    def _off(self, name: str) -> int:
        return self.d[f"VNPU_TINY_MLP_{name}"]

    def _status(self) -> int:
        return self.q.reg_read(self._off("REG_STATE_OFFSET"))

    def _start(self) -> None:
        self.q.reg_write(self._off("REG_CMD_OFFSET"), self._off("CTRL_START_BITMASK"))

    def test_t_pci_mlp_01_identity(self):
        dword = self.q.config_readl(PCI_VENDOR_ID)
        self.assertEqual(dword & 0xFFFF, 0x1234)
        self.assertEqual(dword >> 16, 0x8030)
        rid_class = self.q.config_readl(0x08)
        self.assertEqual(rid_class & 0xFF, 0x02)

    def test_t_pci_mlp_02_bar2_is_4mib(self):
        self.q.set_mse(False)
        self.q.config_writel(0x18, ALL_FF32)
        self.q.config_writel(0x1C, ALL_FF32)
        lo = self.q.config_readl(0x18)
        hi = self.q.config_readl(0x1C)
        raw = (hi << 32) | (lo & ~0xF)
        size = (~raw + 1) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(size, BAR2_SIZE)
        self.q.program_bars()

    def test_t_reg_mlp_01_shuffled_defaults(self):
        self.assertEqual(self.q.reg_read(self._off("REG_MAGIC_OFFSET")), 0x544D4C50)
        self.assertEqual(self.q.reg_read(self._off("REG_SCRATCH0_OFFSET")), 0xCAFE0000)
        self.assertEqual(self.q.reg_read(self._off("REG_STATE_OFFSET")), 0)

    def test_t_reg_mlp_02_hole_at_0x0c(self):
        self.assertEqual(self.q.reg_read(0x0C), ALL_FF32)
        self.assertEqual(self.q.reg_read(0x18), ALL_FF32)
        self.q.reg_write(0x0C, 0xA5A5A5A5)
        self.assertEqual(self.q.reg_read(0x0C), ALL_FF32)

    def test_t_reg_mlp_03_gp_rw_scratch(self):
        off = self._off("REG_SCRATCH0_OFFSET")
        self.q.reg_write(off, 0x11223344)
        self.assertEqual(self.q.reg_read(off), 0x11223344)
        self.q.reg_write(self._off("REG_CMD_OFFSET"), self._off("CTRL_RESET_BITMASK"))
        self.assertEqual(self.q.reg_read(off), 0xCAFE0000)

    def test_t_reg_mlp_04_start_is_bit4(self):
        self.q.reg_write(self._off("REG_OPCODE_OFFSET"), 0x00)
        self.q.reg_write(self._off("REG_CMD_OFFSET"), 0x01)
        self.assertEqual(self._status() & self._off("STAT_DONE_BITMASK"), 0)
        self._start()
        self.assertEqual(self._status() & self._off("STAT_DONE_BITMASK"), 0x100)

    def test_t_op_mlp_01_relu(self):
        src, dst = 0, 16
        for i, v in enumerate((0xFF, 0x00, 0x02, 0xFD)):
            self.q.writeb(self.q.bar2(src + i), v)
        self.q.reg_write(self._off("REG_OPCODE_OFFSET"), 0x20)
        self.q.reg_write(self._off("REG_IN_A_OFFSET"), src)
        self.q.reg_write(self._off("REG_OUT_OFFSET"), dst)
        self.q.reg_write(self._off("REG_LEN_OFFSET"), 4)
        self._start()
        self.assertEqual(self._status() & self._off("STAT_ERR_BITMASK"), 0)
        self.assertEqual(self._status() & self._off("STAT_DONE_BITMASK"), 0x100)
        got = [self.q.readb(self.q.bar2(dst + i)) for i in range(4)]
        self.assertEqual(got, [0x00, 0x00, 0x02, 0x00])

    def test_t_op_mlp_02_matmul_4x4_identity(self):
        a, b, d = 0, 16, 32
        identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        rhs = list(range(1, 17))
        for i, v in enumerate(identity):
            self.q.writeb(self.q.bar2(a + i), v)
        for i, v in enumerate(rhs):
            self.q.writeb(self.q.bar2(b + i), v)
        self.q.reg_write(self._off("REG_OPCODE_OFFSET"), 0x30)
        self.q.reg_write(self._off("REG_IN_A_OFFSET"), a)
        self.q.reg_write(self._off("REG_IN_B_OFFSET"), b)
        self.q.reg_write(self._off("REG_OUT_OFFSET"), d)
        self._start()
        self.assertEqual(self._status() & self._off("STAT_ERR_BITMASK"), 0)
        got = [self.q.readb(self.q.bar2(d + i)) for i in range(16)]
        self.assertEqual(got, rhs)

    def test_t_op_mlp_03_unknown_opcode_ff(self):
        self.q.reg_write(self._off("REG_OPCODE_OFFSET"), 0xFF)
        self._start()
        self.assertEqual(self._status() & self._off("STAT_ERR_BITMASK"), 0x10)
        self.assertEqual(self._status() & self._off("STAT_DONE_BITMASK"), 0x100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
