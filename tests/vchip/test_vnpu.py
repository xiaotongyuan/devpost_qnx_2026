#!/usr/bin/env python3
"""L2: vnpu-pci (h20_lite v3 descriptor + async timer + MSI) over qtest. No guest OS."""

from __future__ import annotations

import struct
import unittest

from qtest_harness import (
    BAR0_BASE,
    BAR2_BASE,
    MSI_TEST_ADDR,
    MSI_TEST_DATA,
    PCI_BAR0,
    PCI_BAR1,
    PCI_BAR2,
    PCI_BAR3,
    PCI_BAR4,
    PCI_BAR5,
    PCI_CAP_ID_MSI,
    PCI_MSI_FLAGS,
    PCI_MSI_FLAGS_64BIT,
    PCI_MSI_FLAGS_ENABLE,
    PCI_MSI_FLAGS_QMASK,
    PCI_ROM,
    PCI_VENDOR_ID,
    REG_DEFAULTS,
    VnpuQtest,
    pack_descriptor,
)

BAR2_SIZE = 64 * 1024 * 1024
BAR2_RESERVED_OFF = 0x3FFF000
BAR2_RESERVED_SIZE = 0x1000
DEFAULT_DELAY_NS = 100_000
ALL_FF32 = 0xFFFFFFFF
ALL_FF64 = 0xFFFFFFFFFFFFFFFF


class TestVnpuPci(unittest.TestCase):
    q: VnpuQtest
    d: dict[str, int]

    @classmethod
    def setUpClass(cls):
        cls.q = VnpuQtest()
        cls.d = cls.q.defs

    @classmethod
    def tearDownClass(cls):
        cls.q.close()

    def setUp(self):
        self.q.system_reset()
        self.q.clear_msi_mailbox()

    # -- helpers -------------------------------------------------------------

    def _status(self) -> int:
        return self.q.reg_read(self.d["VNPU_H20_LITE_REG_STATUS_OFFSET"])

    def _irq_status(self) -> int:
        return self.q.reg_read(self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"])

    def _exec_cycles(self) -> int:
        return self.q.reg_read(self.d["VNPU_H20_LITE_REG_EXEC_CYCLES_OFFSET"])

    def _write_desc(
        self,
        opcode: int,
        src_a: int = 0,
        src_b: int = 0,
        dst: int = 0,
        length: int = 0,
        flags: int = 0,
        *,
        off: int | None = None,
        magic: int | None = None,
        version: int | None = None,
        size: int | None = None,
    ) -> int:
        desc_off = self.d["VNPU_H20_LITE_DESC_BAR2_OFFSET"] if off is None else off
        blob = pack_descriptor(
            magic=self.d["VNPU_H20_LITE_DESC_MAGIC"] if magic is None else magic,
            version=self.d["VNPU_H20_LITE_DESC_VERSION"] if version is None else version,
            size=self.d["VNPU_H20_LITE_DESC_SIZE"] if size is None else size,
            opcode=opcode,
            src_a=src_a,
            src_b=src_b,
            dst=dst,
            length=length,
            flags=flags,
        )
        self.q.write_bar2_bytes(desc_off, blob)
        return desc_off

    def _submit_raw(
        self,
        desc_off: int,
        desc_len: int | None = None,
        *,
        irq_en: bool = False,
        advance: bool = True,
    ) -> int:
        if desc_len is None:
            desc_len = self.d["VNPU_H20_LITE_DESC_SIZE"]
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_OFF_OFFSET"], desc_off)
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"], desc_len)
        extra = self.d["VNPU_H20_LITE_CTRL_IRQ_EN_BITMASK"] if irq_en else 0
        self.q.start(extra=extra)
        if advance:
            self.q.clock_step(DEFAULT_DELAY_NS)
        return self._status()

    def _submit_desc(
        self,
        opcode: int,
        src_a: int = 0,
        src_b: int = 0,
        dst: int = 0,
        length: int = 0,
        flags: int = 0,
        *,
        off: int | None = None,
        desc_len: int | None = None,
        magic: int | None = None,
        version: int | None = None,
        size: int | None = None,
        irq_en: bool = False,
        advance: bool = True,
    ) -> int:
        desc_off = self._write_desc(
            opcode,
            src_a=src_a,
            src_b=src_b,
            dst=dst,
            length=length,
            flags=flags,
            off=off,
            magic=magic,
            version=version,
            size=size,
        )
        return self._submit_raw(
            desc_off, desc_len=desc_len, irq_en=irq_en, advance=advance
        )

    def _enable_msi_and_bme(
        self, addr: int = MSI_TEST_ADDR, data: int = MSI_TEST_DATA
    ) -> int:
        self.q.set_bme(True)
        return self.q.configure_msi(addr=addr, data=data, enable=True)

    # -- PCI / BAR / MMIO / SRAM ---------------------------------------------

    def test_t_pci_01_identity(self):
        dword = self.q.config_readl(PCI_VENDOR_ID)
        self.assertEqual(dword & 0xFFFF, 0x1234)
        self.assertEqual(dword >> 16, 0x8020)
        rid_class = self.q.config_readl(0x08)
        self.assertEqual(rid_class & 0xFF, 0x01)
        self.assertEqual(rid_class >> 16, 0x0B40)

    def test_t_pci_02_bar0_sizing(self):
        self.q.set_mse(False)
        self.q.config_writel(PCI_BAR0, ALL_FF32)
        raw = self.q.config_readl(PCI_BAR0)
        self.assertEqual(raw & 1, 0, "memory BAR")
        self.assertEqual((raw >> 1) & 3, 0, "32-bit")
        self.assertEqual((raw >> 3) & 1, 0, "non-prefetch")
        size = (~(raw & ~0xF) + 1) & 0xFFFFFFFF
        self.assertEqual(size, 4096)
        self.q.program_bars()

    def test_t_pci_03_bar2_sizing(self):
        self.q.set_mse(False)
        self.q.config_writel(PCI_BAR2, ALL_FF32)
        self.q.config_writel(PCI_BAR3, ALL_FF32)
        lo = self.q.config_readl(PCI_BAR2)
        hi = self.q.config_readl(PCI_BAR3)
        self.assertEqual(lo & 1, 0, "memory BAR")
        self.assertEqual((lo >> 1) & 3, 2, "64-bit")
        self.assertEqual((lo >> 3) & 1, 1, "prefetch")
        raw = (hi << 32) | (lo & ~0xF)
        size = (~raw + 1) & ALL_FF64
        self.assertEqual(size, BAR2_SIZE)
        self.q.program_bars()

    def test_t_pci_04_unimplemented_bars(self):
        for off in (PCI_BAR1, PCI_BAR4, PCI_BAR5, PCI_ROM):
            self.assertEqual(self.q.config_readl(off), 0, msg=hex(off))
            self.q.config_writel(off, ALL_FF32)
            self.assertEqual(self.q.config_readl(off), 0, msg=f"sticky {hex(off)}")

    def test_t_pci_05_mse(self):
        self.q.set_mse(False)
        before = self.q.reg_read(0x00)
        self.assertNotEqual(before, 0x20260820)
        self.q.set_mse(True)
        self.assertEqual(self.q.reg_read(0x00), 0x20260820)

    def test_t_pci_06_programmed_bases(self):
        self.assertEqual(self.q.config_readl(PCI_BAR0) & ~0xF, BAR0_BASE)
        lo = self.q.config_readl(PCI_BAR2)
        hi = self.q.config_readl(PCI_BAR3)
        base = (hi << 32) | (lo & ~0xF)
        self.assertEqual(base, BAR2_BASE)
        self.assertEqual(BAR0_BASE % 4096, 0)
        self.assertEqual(BAR2_BASE % BAR2_SIZE, 0)

    def test_t_pci_07_bme_gates_msi(self):
        # Program MSI capability with MSI enabled, but keep PCI_COMMAND_MASTER cleared.
        self.q.set_bme(False)
        self.q.configure_msi(addr=MSI_TEST_ADDR, data=MSI_TEST_DATA, enable=True)
        self.q.clear_msi_mailbox()

        st = self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=True)
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(
            self.q.read_msi_mailbox(),
            0,
            "MSI write must be blocked when Bus Master Enable (BME) is cleared",
        )

        # Ack IRQ, enable BME, submit again -> MSI write lands in guest RAM.
        self.q.reg_write(
            self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"],
            self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"],
        )
        self.q.set_bme(True)
        st = self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=True)
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.read_msi_mailbox(), MSI_TEST_DATA)

    def test_t_pci_08_unimplemented_mmio(self):
        for off in (0x10, 0x14, 0x18, 0x1C, 0x20, 0x34):
            self.assertEqual(self.q.reg_read(off), ALL_FF32, msg=hex(off))

    def test_t_pci_09_msi_capability(self):
        cap = self.q.find_capability(PCI_CAP_ID_MSI)
        self.assertIsNotNone(cap, "PCI MSI capability must be advertised")
        assert cap is not None
        flags = self.q.config_readw(cap + PCI_MSI_FLAGS)
        self.assertEqual(flags & PCI_MSI_FLAGS_ENABLE, 0, "MSI disabled after reset")
        self.assertNotEqual(flags & PCI_MSI_FLAGS_64BIT, 0, "64-bit MSI address capable")
        self.assertEqual((flags & PCI_MSI_FLAGS_QMASK) >> 1, 0, "1 MSI vector (2^0)")

    def test_t_reg_01_reset_defaults_shuffled(self):
        order = [0x30, 0x04, 0x28, 0x00, 0x24, 0x0C, 0x2C, 0x08]
        for off in order:
            with self.subTest(off=hex(off)):
                self.assertEqual(self.q.reg_read(off), REG_DEFAULTS[off])

    def test_t_reg_02_rw_roundtrip(self):
        pairs = {
            self.d["VNPU_H20_LITE_REG_DESC_OFF_OFFSET"]: BAR2_RESERVED_OFF,
            self.d["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"]: 32,
        }
        for off, val in pairs.items():
            self.q.reg_write(off, val)
        for off, val in pairs.items():
            self.assertEqual(self.q.reg_read(off), val)

    def test_t_reg_03_irq_en_no_start(self):
        irq_en = self.d["VNPU_H20_LITE_CTRL_IRQ_EN_BITMASK"]
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_CTRL_OFFSET"], irq_en)
        self.assertEqual(self.q.reg_read(self.d["VNPU_H20_LITE_REG_CTRL_OFFSET"]), irq_en)
        self.assertEqual(self._status(), 0)

    def test_t_reg_04_reserved_ctrl_bits(self):
        self.q.reg_write(0x08, 0xFFFFFFF8)
        self.assertEqual(self.q.reg_read(0x08), 0)

    def test_t_reg_05_ro_writes_ignored(self):
        self.q.reg_write(0x00, 0)
        self.q.reg_write(0x04, 0)
        self.q.reg_write(0x0C, 7)
        self.q.reg_write(0x24, 0xDEADBEEF)
        self.assertEqual(self.q.reg_read(0x00), 0x20260820)
        self.assertEqual(self.q.reg_read(0x04), 0x010005DC)
        self.assertEqual(self.q.reg_read(0x0C), 0)
        self.assertEqual(self.q.reg_read(0x24), 0)

    def test_t_reg_06_hole_offsets(self):
        for off in (0x10, 0x14, 0x18, 0x1C, 0x20, 0x34, 0x100, 0xFFC):
            self.q.reg_write(off, 0xA5A5A5A5)
            self.assertEqual(self.q.reg_read(off), ALL_FF32, msg=hex(off))

    def test_t_reg_07_byte_access(self):
        self.assertEqual(self.q.readb(self.q.bar0(0x00)), 0xFF)
        self.q.writeb(self.q.bar0(0x08), 0x01)
        self.assertEqual(self.q.reg_read(0x08), 0)

    def test_t_reg_08_halfword_write(self):
        self.q.writew(self.q.bar0(0x08), 0x0001)
        self.assertEqual(self.q.reg_read(0x08), 0)

    def test_t_reg_09_qword_read_not_concat(self):
        got = self.q.readq(self.q.bar0(0x00))
        concat = REG_DEFAULTS[0x00] | (REG_DEFAULTS[0x04] << 32)
        self.assertNotEqual(got, concat)
        self.assertEqual(got, ALL_FF64)

    def test_t_reg_10_unaligned_dword(self):
        self.assertEqual(self.q.readl(self.q.bar0(0x02)), ALL_FF32)

    def test_t_reg_11_ctrl_reset_keeps_sram(self):
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_OFF_OFFSET"], BAR2_RESERVED_OFF)
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"], 32)
        self.q.writeb(self.q.bar2(0), 0xA5)
        self.q.ctrl_reset()
        for off, val in REG_DEFAULTS.items():
            self.assertEqual(self.q.reg_read(off), val, msg=hex(off))
        self.assertEqual(self.q.readb(self.q.bar2(0)), 0xA5)

    def test_t_mem_01_access_sizes(self):
        self.q.writeb(self.q.bar2(0), 0x5A)
        self.assertEqual(self.q.readb(self.q.bar2(0)), 0x5A)
        self.q.writew(self.q.bar2(2), 0xBEEF)
        self.assertEqual(self.q.readw(self.q.bar2(2)), 0xBEEF)
        self.q.writel(self.q.bar2(4), 0xA5A5A5A5)
        self.assertEqual(self.q.readl(self.q.bar2(4)), 0xA5A5A5A5)
        self.q.writeq(self.q.bar2(8), 0x1122334455667788)
        self.assertEqual(self.q.readq(self.q.bar2(8)), 0x1122334455667788)

    def test_t_mem_02_last_qword(self):
        addr = self.q.bar2(BAR2_SIZE - 8)
        self.q.writeq(addr, 0xDEADBEEFCAFEBABE)
        self.assertEqual(self.q.readq(addr), 0xDEADBEEFCAFEBABE)

    def test_t_mem_03_outside_window(self):
        self.q.reg_write(0x08, 0x4)
        before = self._status()
        self.q.readl(self.q.bar2(BAR2_SIZE))
        self.q.writel(self.q.bar2(BAR2_SIZE), 0x1)
        self.assertEqual(self._status(), before)

    def test_t_mem_04_sram_isolated_from_regs(self):
        snap = {off: self.q.reg_read(off) for off in REG_DEFAULTS}
        self.q.writel(self.q.bar2(0x40), 0x11111111)
        for off, val in snap.items():
            self.assertEqual(self.q.reg_read(off), val, msg=hex(off))

    def test_t_mem_05_sram_zero_at_reset(self):
        self.assertEqual(self.q.readb(self.q.bar2(0)), 0)
        self.assertEqual(self.q.readq(self.q.bar2(0)), 0)
        self.assertEqual(self.q.readq(self.q.bar2(BAR2_RESERVED_OFF)), 0)

    # -- Four descriptor ops -------------------------------------------------

    def test_t_op_00_idle_status(self):
        self.assertEqual(self._status(), 0)
        self.assertEqual(self._irq_status(), 0)

    def test_t_op_01_nop(self):
        self.q.writeb(self.q.bar2(0), 0x3C)
        st = self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"])
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(self._exec_cycles(), 1)
        self.assertEqual(self.q.readb(self.q.bar2(0)), 0x3C)

    def test_t_op_02_dot_product(self):
        self.q.write_bar2_bytes(0, bytes([1, 2, 3, 4]))
        self.q.write_bar2_bytes(16, bytes([1, 1, 1, 1]))
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=4,
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(self._exec_cycles(), 4)
        self.assertEqual(self.q.readl(self.q.bar2(32)), 10)

    def test_t_op_03_dot_zero_length(self):
        self.q.writel(self.q.bar2(32), 0xFFFFFFFF)
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=0,
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0)

    def test_t_op_04_dot_signed(self):
        self.q.writeb(self.q.bar2(0), 0xFF)  # -1
        self.q.writeb(self.q.bar2(16), 2)
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=1,
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0xFFFFFFFE)

    def test_t_op_05_relu(self):
        inp = struct.pack("<8b", -128, -5, -1, 0, 1, 42, 127, -100)
        expected = struct.pack("<8b", 0, 0, 0, 0, 1, 42, 127, 0)
        self.q.write_bar2_bytes(0, inp)
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_RELU"],
            src_a=0,
            dst=64,
            length=len(inp),
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(self._exec_cycles(), len(inp))
        self.assertEqual(self.q.read_bar2_bytes(64, len(inp)), expected)

    def test_t_op_06_matmul_4x4(self):
        # A * B with signed int8 values -> int8[16] (truncated modulo 256 per int8_matmul_4x4 kernel)
        mat_a = [
            1, 2, -1, 0,
            0, -3, 4, 1,
            2, 0, 0, -2,
            -1, 1, 1, 1,
        ]
        mat_b = [
            2, 0, 1, -1,
            1, 3, 0, 2,
            0, -1, 2, 1,
            4, 1, 0, -2,
        ]
        self.q.write_bar2_bytes(0, struct.pack("<16b", *mat_a))
        self.q.write_bar2_bytes(64, struct.pack("<16b", *mat_b))
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
            src_a=0,
            src_b=64,
            dst=128,
            length=16,
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(self._exec_cycles(), 16)
        got = list(struct.unpack("<16b", self.q.read_bar2_bytes(128, 16)))
        expected = [
            ((sum(mat_a[r * 4 + k] * mat_b[k * 4 + c] for k in range(4)) + 128) % 256)
            - 128
            for r in range(4)
            for c in range(4)
        ]
        self.assertEqual(got, expected)

    def test_t_op_07_descriptor_at_top_of_reserved_window(self):
        # Last valid 32-byte slot inside the reserved 4 KiB window.
        top_slot = BAR2_SIZE - 32
        self.q.write_bar2_bytes(0, bytes([3, 4]))
        self.q.write_bar2_bytes(16, bytes([5, 6]))
        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=2,
            off=top_slot,
        )
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 3 * 5 + 4 * 6)

    def test_t_op_08_back_to_back_submissions(self):
        st1 = self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"])
        self.assertEqual(st1, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.q.write_bar2_bytes(0, bytes([2, 3, 4, 5]))
        self.q.write_bar2_bytes(16, bytes([1, 1, 1, 1]))
        st2 = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=4,
        )
        self.assertEqual(st2, self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 14)

    # -- Descriptor & operand validation (no SRAM pollution) -----------------

    def _assert_err_and_clean_dst(self, dst_off: int, sentinel: int) -> None:
        st = self._status()
        done_err = (
            self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"]
            | self.d["VNPU_H20_LITE_STAT_ERR_BITMASK"]
        )
        self.assertEqual(st, done_err)
        self.assertEqual(
            self._irq_status() & self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
            self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
        )
        self.assertEqual(self.q.readl(self.q.bar2(dst_off)), sentinel)

    def test_t_val_01_bad_desc_off_and_len(self):
        sentinel = 0x5A5A5A5A
        self.q.writel(self.q.bar2(32), sentinel)

        # Every candidate location holds a fully valid descriptor (clipped to
        # BAR2 where it would run off the end), so only the offset or length can
        # make START fail. A zero-filled location would fail on the magic alone
        # and hide a missing bounds check. If the device wrongly executed one,
        # it would overwrite the sentinel and finish with DONE and no ERR.
        valid_blob = pack_descriptor(
            magic=self.d["VNPU_H20_LITE_DESC_MAGIC"],
            version=self.d["VNPU_H20_LITE_DESC_VERSION"],
            size=self.d["VNPU_H20_LITE_DESC_SIZE"],
            opcode=self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=4,
            flags=0,
        )

        def place_valid(off: int) -> None:
            fits = max(0, min(len(valid_blob), BAR2_SIZE - off))
            if fits:
                self.q.write_bar2_bytes(off, valid_blob[:fits])

        cases = [
            ("desc_off_zero", 0, 32),
            ("desc_off_below_reserved", BAR2_RESERVED_OFF - 32, 32),
            ("desc_off_straddles_reserved_start", BAR2_RESERVED_OFF - 16, 32),
            ("desc_off_past_bar2_end", BAR2_SIZE - 16, 32),
            ("desc_off_at_bar2_end", BAR2_SIZE, 32),
            ("desc_len_zero", BAR2_RESERVED_OFF, 0),
            ("desc_len_short", BAR2_RESERVED_OFF, 16),
            ("desc_len_31", BAR2_RESERVED_OFF, 31),
            ("desc_len_33", BAR2_RESERVED_OFF, 33),
            ("desc_len_64", BAR2_RESERVED_OFF, 64),
        ]
        for name, desc_off, desc_len in cases:
            with self.subTest(case=name):
                self.q.reg_write(
                    self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"],
                    self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
                    | self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
                )
                self.q.writel(self.q.bar2(32), sentinel)
                place_valid(desc_off)
                self._submit_raw(desc_off, desc_len=desc_len)
                self._assert_err_and_clean_dst(32, sentinel)
                self.assertEqual(
                    self._irq_status(), self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"]
                )

    def test_t_val_02_bad_magic_version_size_opcode(self):
        sentinel = 0xCAFEBABE
        self.q.writel(self.q.bar2(32), sentinel)

        cases = [
            ("bad_magic", {"magic": 0x12345678}),
            ("bad_version_0", {"version": 0}),
            ("bad_version_2", {"version": 2}),
            ("bad_size_16", {"size": 16}),
            ("bad_size_64", {"size": 64}),
            ("bad_opcode_ff", {"opcode": 0xFF}),
            ("bad_opcode_4", {"opcode": 0x04}),
        ]
        for name, overrides in cases:
            with self.subTest(case=name):
                self.q.reg_write(
                    self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"],
                    self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
                    | self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
                )
                opcode = overrides.pop("opcode", self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"])
                self._submit_desc(
                    opcode,
                    src_a=0,
                    src_b=16,
                    dst=32,
                    length=4,
                    **overrides,
                )
                self._assert_err_and_clean_dst(32, sentinel)
                self.assertEqual(
                    self._irq_status(), self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"]
                )

    def test_t_val_03_oob_including_reserved_window(self):
        sentinel = 0xA1B2C3D4
        self.q.writel(self.q.bar2(32), sentinel)
        # Ensure reserved descriptor window cannot be used or overwritten by tensor ops.
        cases = [
            (
                "dot_src_a_into_reserved",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                BAR2_RESERVED_OFF - 2,
                16,
                32,
                4,
            ),
            (
                "dot_src_b_in_reserved",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                BAR2_RESERVED_OFF,
                32,
                4,
            ),
            (
                "dot_dst_into_reserved",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                16,
                BAR2_RESERVED_OFF - 2,
                0,
            ),
            (
                "dot_dst_past_bar2",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                16,
                BAR2_SIZE - 2,
                0,
            ),
            (
                "relu_src_into_reserved",
                self.d["VNPU_H20_LITE_OP_RELU"],
                BAR2_RESERVED_OFF - 1,
                0,
                32,
                4,
            ),
            (
                "relu_dst_into_reserved",
                self.d["VNPU_H20_LITE_OP_RELU"],
                0,
                0,
                BAR2_RESERVED_OFF - 2,
                4,
            ),
            (
                "matmul_src_a_into_reserved",
                self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
                BAR2_RESERVED_OFF - 8,
                64,
                32,
                16,
            ),
            (
                "matmul_dst_into_reserved",
                self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
                0,
                64,
                BAR2_RESERVED_OFF - 8,
                16,
            ),
        ]
        for name, opcode, src_a, src_b, dst, length in cases:
            with self.subTest(case=name):
                self.q.reg_write(
                    self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"],
                    self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
                    | self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
                )
                self._submit_desc(opcode, src_a=src_a, src_b=src_b, dst=dst, length=length)
                self._assert_err_and_clean_dst(32, sentinel)
                # Descriptor magic in reserved window must remain intact.
                self.assertEqual(
                    self.q.readl(self.q.bar2(BAR2_RESERVED_OFF)),
                    self.d["VNPU_H20_LITE_DESC_MAGIC"],
                )

    def test_t_val_04_overlap_and_self_overlap(self):
        # Populate SRAM with a known pattern and verify NO byte is modified on overlap errors.
        pattern = bytes((0x30 + i) & 0xFF for i in range(256))
        cases = [
            (
                "dot_partial_src_a_dst",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                64,
                2,
                4,
            ),
            (
                "dot_partial_src_b_dst",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                64,
                66,
                4,
            ),
            (
                "dot_self_overlap_src_a_eq_src_b",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                0,
                64,
                4,
            ),
            (
                "dot_self_overlap_src_a_eq_dst",
                self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
                0,
                64,
                0,
                4,
            ),
            (
                "relu_partial_overlap",
                self.d["VNPU_H20_LITE_OP_RELU"],
                16,
                0,
                20,
                8,
            ),
            (
                "relu_self_overlap_inplace",
                self.d["VNPU_H20_LITE_OP_RELU"],
                16,
                0,
                16,
                8,
            ),
            (
                "matmul_self_overlap_a_eq_b",
                self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
                0,
                0,
                128,
                16,
            ),
            (
                "matmul_self_overlap_a_eq_dst",
                self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
                0,
                64,
                0,
                16,
            ),
            (
                "matmul_partial_b_dst",
                self.d["VNPU_H20_LITE_OP_MATMUL_4X4"],
                0,
                64,
                72,
                16,
            ),
        ]
        for name, opcode, src_a, src_b, dst, length in cases:
            with self.subTest(case=name):
                self.q.write_bar2_bytes(0, pattern)
                self.q.reg_write(
                    self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"],
                    self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
                    | self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"],
                )
                st = self._submit_desc(
                    opcode, src_a=src_a, src_b=src_b, dst=dst, length=length
                )
                self.assertEqual(
                    st,
                    self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"]
                    | self.d["VNPU_H20_LITE_STAT_ERR_BITMASK"],
                )
                self.assertEqual(
                    self._irq_status(), self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"]
                )
                self.assertEqual(
                    self.q.read_bar2_bytes(0, len(pattern)),
                    pattern,
                    "Overlap error must not corrupt SRAM",
                )

    # -- Async timer: BUSY visibility, snapshot, duplicate START, in-flight reset --

    def test_t_async_01_busy_visible_and_ignores_duplicate_start(self):
        self._enable_msi_and_bme()
        self.q.write_bar2_bytes(0, bytes([2, 3, 4, 5]))
        self.q.write_bar2_bytes(16, bytes([1, 1, 1, 1]))
        self.q.writel(self.q.bar2(32), 0xDEADBEEF)

        st = self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=4,
            irq_en=True,
            advance=False,
        )
        # Immediately after START: BUSY is set, DONE/ERR/IRQ_STATUS are 0, dst not written yet.
        self.assertEqual(st, self.d["VNPU_H20_LITE_STAT_BUSY_BITMASK"])
        self.assertEqual(self._irq_status(), 0)
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0xDEADBEEF)
        self.assertEqual(self.q.read_msi_mailbox(), 0)

        # Mid-flight: still BUSY.
        self.q.clock_step(DEFAULT_DELAY_NS // 2)
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_BUSY_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0xDEADBEEF)

        # Duplicate START while BUSY (even with IRQ_EN=0) must be ignored and must not clear IRQ_EN.
        self.q.start(extra=0)
        self.assertEqual(
            self.q.reg_read(self.d["VNPU_H20_LITE_REG_CTRL_OFFSET"]),
            self.d["VNPU_H20_LITE_CTRL_IRQ_EN_BITMASK"],
        )

        # Finish timer -> DONE, result written, IRQ latched, MSI delivered.
        self.q.clock_step(DEFAULT_DELAY_NS)
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self._irq_status(), self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 14)
        self.assertEqual(self.q.read_msi_mailbox(), MSI_TEST_DATA)

    def test_t_async_02_descriptor_snapshot_at_start(self):
        self.q.write_bar2_bytes(0, bytes([7, 8]))
        self.q.write_bar2_bytes(16, bytes([2, 3]))
        self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=2,
            advance=False,
        )
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_BUSY_BITMASK"])

        # Clobber descriptor in BAR2 and corrupt DESC_OFF/DESC_LEN while in-flight.
        self.q.write_bar2_bytes(BAR2_RESERVED_OFF, b"\x00" * 32)
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_OFF_OFFSET"], 0)
        self.q.reg_write(self.d["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"], 0)

        # Execution must still succeed using the snapshotted descriptor.
        self.q.clock_step(DEFAULT_DELAY_NS)
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_DONE_BITMASK"])
        self.assertEqual(self.q.readl(self.q.bar2(32)), 7 * 2 + 8 * 3)

    def test_t_async_03_inflight_ctrl_reset_cancels_timer_and_keeps_sram(self):
        self._enable_msi_and_bme()
        self.q.write_bar2_bytes(0, bytes([5, 6]))
        self.q.write_bar2_bytes(16, bytes([1, 1]))
        self.q.writel(self.q.bar2(32), 0x77777777)

        self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=2,
            irq_en=True,
            advance=False,
        )
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_BUSY_BITMASK"])

        # Reset while in-flight.
        self.q.ctrl_reset()
        self.assertEqual(self._status(), 0)
        self.assertEqual(self._irq_status(), 0)

        # Advance virtual clock well past original deadline -> canceled timer must NOT fire.
        self.q.clock_step(DEFAULT_DELAY_NS * 5)
        self.assertEqual(self._status(), 0)
        self.assertEqual(self._irq_status(), 0)
        self.assertEqual(self.q.read_msi_mailbox(), 0)
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0x77777777)
        self.assertEqual(self.q.readb(self.q.bar2(0)), 5)

    def test_t_async_04_inflight_system_reset_cancels_timer_and_zeroes_sram(self):
        self._enable_msi_and_bme()
        self.q.write_bar2_bytes(0, bytes([9, 9]))
        self.q.write_bar2_bytes(16, bytes([2, 2]))
        self._submit_desc(
            self.d["VNPU_H20_LITE_OP_INT8_DOT_PRODUCT"],
            src_a=0,
            src_b=16,
            dst=32,
            length=2,
            irq_en=True,
            advance=False,
        )
        self.assertEqual(self._status(), self.d["VNPU_H20_LITE_STAT_BUSY_BITMASK"])

        self.q.system_reset()
        self.q.clear_msi_mailbox()
        self.q.clock_step(DEFAULT_DELAY_NS * 5)
        self.assertEqual(self._status(), 0)
        self.assertEqual(self._irq_status(), 0)
        self.assertEqual(self.q.read_msi_mailbox(), 0)
        self.assertEqual(self.q.readl(self.q.bar2(32)), 0)
        self.assertEqual(self.q.readb(self.q.bar2(0)), 0)

    # -- IRQ cause, RW1C ack, MSI enable/disable, CTRL_IRQ_EN ----------------

    def test_t_irq_01_cause_and_rw1c_ack(self):
        irq_off = self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"]
        irq_done = self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
        irq_err = self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"]

        # Writing 1 to unset bits must NOT set them.
        self.q.reg_write(irq_off, irq_done | irq_err)
        self.assertEqual(self._irq_status(), 0)

        # Success latches IRQ_DONE.
        self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"])
        self.assertEqual(self._irq_status(), irq_done)

        # Writing 0 does NOT clear IRQ_DONE.
        self.q.reg_write(irq_off, 0)
        self.assertEqual(self._irq_status(), irq_done)

        # Error without acking previous DONE accumulates IRQ_DONE | IRQ_ERR.
        self._submit_desc(0xFF)
        self.assertEqual(self._irq_status(), irq_done | irq_err)

        # RW1C partial clear: clearing IRQ_DONE leaves IRQ_ERR intact.
        self.q.reg_write(irq_off, irq_done)
        self.assertEqual(self._irq_status(), irq_err)

        # Clearing IRQ_ERR brings IRQ_STATUS to 0.
        self.q.reg_write(irq_off, irq_err)
        self.assertEqual(self._irq_status(), 0)

    def test_t_irq_02_msi_enable_disable_and_ctrl_irq_en(self):
        irq_off = self.d["VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET"]
        irq_done = self.d["VNPU_H20_LITE_IRQ_DONE_BITMASK"]
        irq_err = self.d["VNPU_H20_LITE_IRQ_ERR_BITMASK"]

        # 1) MSI enabled + BME + CTRL_IRQ_EN=1 -> MSI delivered on success.
        self._enable_msi_and_bme(addr=MSI_TEST_ADDR, data=0x4567)
        self.q.clear_msi_mailbox()
        self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=True)
        self.assertEqual(self._irq_status(), irq_done)
        self.assertEqual(self.q.read_msi_mailbox(), 0x4567)

        # 2) MSI enabled + BME + CTRL_IRQ_EN=1 -> MSI delivered on error too.
        self.q.reg_write(irq_off, irq_done | irq_err)
        self.q.clear_msi_mailbox()
        self._submit_desc(0xFE, irq_en=True)
        self.assertEqual(self._irq_status(), irq_err)
        self.assertEqual(self.q.read_msi_mailbox(), 0x4567)

        # 3) CTRL_IRQ_EN=0 suppresses MSI, while IRQ_STATUS still latches.
        self.q.reg_write(irq_off, irq_done | irq_err)
        self.q.clear_msi_mailbox()
        self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=False)
        self.assertEqual(self._irq_status(), irq_done)
        self.assertEqual(self.q.read_msi_mailbox(), 0)

        # 4) PCI MSI disabled + CTRL_IRQ_EN=1 suppresses MSI, while IRQ_STATUS still latches.
        self.q.reg_write(irq_off, irq_done | irq_err)
        self.q.set_msi_enable(False)
        self.q.clear_msi_mailbox()
        self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=True)
        self.assertEqual(self._irq_status(), irq_done)
        self.assertEqual(self.q.read_msi_mailbox(), 0)

        # 5) Re-enabling PCI MSI restores delivery.
        self.q.reg_write(irq_off, irq_done | irq_err)
        self.q.set_msi_enable(True)
        self.q.clear_msi_mailbox()
        self._submit_desc(self.d["VNPU_H20_LITE_OP_NOP"], irq_en=True)
        self.assertEqual(self._irq_status(), irq_done)
        self.assertEqual(self.q.read_msi_mailbox(), 0x4567)


class TestVnpuPciCustomDelay(unittest.TestCase):
    def test_t_async_05_custom_exec_delay_property(self):
        q = VnpuQtest(device_props={"exec-delay-ns": 500_000})
        try:
            d = q.defs
            q.program_bars()
            q.write_bar2_bytes(
                d["VNPU_H20_LITE_DESC_BAR2_OFFSET"],
                pack_descriptor(
                    magic=d["VNPU_H20_LITE_DESC_MAGIC"],
                    version=d["VNPU_H20_LITE_DESC_VERSION"],
                    size=d["VNPU_H20_LITE_DESC_SIZE"],
                    opcode=d["VNPU_H20_LITE_OP_NOP"],
                ),
            )
            q.reg_write(
                d["VNPU_H20_LITE_REG_DESC_OFF_OFFSET"],
                d["VNPU_H20_LITE_DESC_BAR2_OFFSET"],
            )
            q.reg_write(
                d["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"],
                d["VNPU_H20_LITE_DESC_SIZE"],
            )
            q.start()
            q.clock_step(250_000)
            self.assertEqual(
                q.reg_read(d["VNPU_H20_LITE_REG_STATUS_OFFSET"]),
                d["VNPU_H20_LITE_STAT_BUSY_BITMASK"],
            )
            q.clock_step(300_000)
            self.assertEqual(
                q.reg_read(d["VNPU_H20_LITE_REG_STATUS_OFFSET"]),
                d["VNPU_H20_LITE_STAT_DONE_BITMASK"],
            )
        finally:
            q.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
