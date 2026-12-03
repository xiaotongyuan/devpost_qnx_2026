#!/usr/bin/env python3
"""L1: gen_vchip.py writes one canonical hardware header per chip and matches golden files."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "chips" / "h20_lite" / "spec.json"
TINY_SPEC = ROOT / "chips" / "tiny_mlp" / "spec.json"
GEN = ROOT / "tools" / "gen_vchip.py"
CHIP_GEN_DIR = ROOT / "chips" / "h20_lite" / "generated"
QEMU_GEN_DIR = ROOT / "qemu" / "device" / "generated"
GOLDEN_DIR = ROOT / "tests" / "generator" / "golden"
HW_NAME = "vnpu_h20_lite_hw_defs.h"
DEFINE_RE = re.compile(r"^#define\s+(\S+)\s+(\S+)")


def parse_defines(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = DEFINE_RE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def overlay_spec_opcodes(text: str, spec: dict) -> str:
    """Keep golden formatting; opcode numbers follow the live spec.

    Codelab Part B changes tiny_mlp OP_INT8_DOT_PRODUCT without rewriting goldens.
    """
    prefix = spec["chip_name"].upper()
    for op in spec["compute_arch"]["supported_ops"]:
        pattern = rf"(#define {re.escape(prefix)}_{re.escape(op['name'])}\s+)\S+"
        text, n = re.subn(pattern, rf"\g<1>{op['code']}", text, count=1)
        if n != 1:
            raise AssertionError(f"golden missing {prefix}_{op['name']}")
    return text


class TestGenHeaders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hw = QEMU_GEN_DIR / HW_NAME
        cls.pci_c = QEMU_GEN_DIR / "vnpu_h20_lite.c"
        for spec in (SPEC, TINY_SPEC):
            subprocess.run(
                [sys.executable, str(GEN), "--spec", str(spec)],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
        cls.hw_text = cls.hw.read_text(encoding="utf-8")
        cls.hw_defs = parse_defines(cls.hw_text)
        cls.spec = json.loads(SPEC.read_text(encoding="utf-8"))

    def test_t_gen_01_writes_canonical_header_only(self):
        self.assertTrue(self.hw.is_file(), f"missing {self.hw}")
        self.assertEqual(
            sorted(p.name for p in CHIP_GEN_DIR.iterdir()), ["manifest.json"]
        )
        for legacy in ("hw_defs.h", "drv_defs.h"):
            self.assertFalse((CHIP_GEN_DIR / legacy).exists(), legacy)
            self.assertFalse((ROOT / "qemu" / "device" / legacy).exists(), legacy)

    def test_t_gen_02_one_header_per_chip(self):
        names = sorted(p.name for p in QEMU_GEN_DIR.glob("*.h"))
        self.assertEqual(
            names, ["vnpu_h20_lite_hw_defs.h", "vnpu_tiny_mlp_hw_defs.h"]
        )
        self.assertIn("#ifndef VNPU_H20_LITE_HW_DEFS_H", self.hw_text)

    def test_t_gen_03_identity_and_bars_match_spec(self):
        p = self.spec["pcie"]
        name = self.spec["chip_name"].upper()
        self.assertEqual(self.hw_defs[f"{name}_VENDOR_ID"], p["vendor_id"])
        self.assertEqual(self.hw_defs[f"{name}_DEVICE_ID"], p["device_id"])
        self.assertEqual(self.hw_defs[f"{name}_REVISION_ID"], p["revision_id"])
        self.assertEqual(
            self.hw_defs[f"{name}_BAR0_SIZE"], f"{p['bar0_mmio_size_bytes']}ULL"
        )

    def test_t_gen_04_register_offsets_match_spec(self):
        name = self.spec["chip_name"].upper()
        for reg in self.spec["registers"]:
            self.assertEqual(
                self.hw_defs[f"{name}_{reg['name']}_OFFSET"],
                reg["offset"],
                msg=reg["name"],
            )
            self.assertEqual(
                self.hw_defs[f"{name}_{reg['name']}_DEF"],
                reg["default"],
                msg=reg["name"] + " default",
            )

    def test_t_gen_05_opcodes_and_bitfields_match_spec(self):
        name = self.spec["chip_name"].upper()
        for op in self.spec["compute_arch"]["supported_ops"]:
            self.assertEqual(self.hw_defs[f"{name}_{op['name']}"], op["code"])
        expected_bits: dict[str, str] = {}
        for reg in self.spec["registers"]:
            for bit_name, bit_pos in (reg.get("bits") or {}).items():
                val = 1 << int(bit_pos)
                expected_bits[bit_name] = f"0x{val:02x}" if val <= 0xFF else f"0x{val:x}"
        self.assertTrue(expected_bits)
        for bit_name, bit_val in expected_bits.items():
            self.assertEqual(self.hw_defs[f"{name}_{bit_name}_BITMASK"], bit_val)

    def test_t_gen_06_matches_golden_files(self):
        for stem in ("h20_lite", "tiny_mlp"):
            name = f"vnpu_{stem}_hw_defs.h"
            golden = GOLDEN_DIR / stem / name
            spec = json.loads(
                (ROOT / "chips" / stem / "spec.json").read_text(encoding="utf-8")
            )
            self.assertTrue(golden.is_file(), f"commit {golden}")
            self.assertEqual(
                sorted(p.name for p in golden.parent.iterdir()), [name]
            )
            self.assertEqual(
                (QEMU_GEN_DIR / name).read_text(encoding="utf-8"),
                overlay_spec_opcodes(golden.read_text(encoding="utf-8"), spec),
                stem,
            )

    def test_t_gen_07_emits_canonical_qemu_device(self):
        self.assertTrue(self.pci_c.is_file(), f"missing {self.pci_c}")
        text = self.pci_c.read_text(encoding="utf-8")
        name = self.spec["chip_name"].upper()
        prefix = name.lower()
        self.assertIn('TYPE_VNPU_PCI "vnpu-pci"', text)
        self.assertIn(f'#include "{HW_NAME}"', text)
        self.assertIn("pci_register_bar", text)
        self.assertIn(f"{name}_VENDOR_ID", text)
        self.assertIn(f"{name}_STAT_ERR_BITMASK", text)
        self.assertIn("PCI_BASE_ADDRESS_MEM_TYPE_64", text)
        self.assertIn("msi_init", text)
        self.assertIn("QEMU_CLOCK_VIRTUAL", text)
        for symbol in (
            f"{prefix}_register_model",
            f"{prefix}_bar0_read",
            f"{prefix}_bar0_write",
            f"{prefix}_bar2_span",
            f"{prefix}_get_model_data",
            f"{prefix}_set_model_data",
            f"{prefix}_schedule_complete",
            f"{prefix}_finish",
            "on_reg_ctrl_write",
            "on_complete",
        ):
            self.assertIn(symbol, text, symbol)
            self.assertIn(symbol, self.hw_text, symbol)
        for reg in self.spec["registers"]:
            reg_lower = reg["name"].lower()
            self.assertIn(f"on_{reg_lower}_read", self.hw_text)
            self.assertIn(f"on_{reg_lower}_write", self.hw_text)
        for forbidden in (
            f"{name}_OP_INT8_DOT_PRODUCT",
            f"{name}_OP_RELU",
            f"{name}_OP_MATMUL_4X4",
            "ldl_le_p",
            "pending_desc",
            "__attribute__((weak))",
        ):
            self.assertNotIn(forbidden, text, forbidden)
        self.assertNotIn("weak", self.hw_text)
        for legacy in ("vnpu_pci.c", "vnpu_tiny_mlp.c", "vnpu_tiny_mlp_hw_defs.h"):
            self.assertFalse((ROOT / "qemu" / "device" / legacy).exists(), legacy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
