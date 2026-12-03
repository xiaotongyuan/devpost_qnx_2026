#!/usr/bin/env python3
"""L1: Schema v2 validate. T-GEN-06 remains golden-header match in test_headers.py."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
SPEC = ROOT / "chips" / "h20_lite" / "spec.json"
TINY = ROOT / "chips" / "tiny_mlp" / "spec.json"
GEN = ROOT / "tools" / "gen_vchip.py"
QEMU_GEN = ROOT / "qemu" / "device" / "generated"

sys.path.insert(0, str(TOOLS))
import schema  # noqa: E402
import recipe  # noqa: E402
import gen_vchip  # noqa: E402


def _op_codes(spec: dict) -> dict[str, int]:
    return {
        op["name"]: schema.parse_int(op["code"], op["name"])
        for op in spec["compute_arch"]["supported_ops"]
    }


def _op_code(spec: dict, name: str) -> int:
    return _op_codes(spec)[name]


def _load() -> dict:
    return json.loads(SPEC.read_text(encoding="utf-8"))


def _legacy_v2_spec() -> dict:
    """In-memory Schema 2.0 MMIO-doorbell h20_lite spec for v2 compatibility tests."""
    return {
        "schema_version": "2.0",
        "chip_name": "VNPU_H20_LITE",
        "qemu_device_name": "vnpu-pci",
        "description": "Legacy Schema 2.0 MMIO-doorbell h20_lite fixture",
        "pcie": {
            "vendor_id": "0x1234",
            "device_id": "0x8020",
            "revision_id": "0x01",
            "bar0_mmio_size_bytes": 4096,
            "bar2_vram_size_mb": 64,
            "msi": {"enabled": False, "vectors": 1},
        },
        "compute_arch": {
            "mac_units": 256,
            "clock_mhz": 1500,
            "supported_ops": [
                {"name": "OP_NOP", "code": "0x00", "kernel": "nop"},
                {"name": "OP_INT8_DOT_PRODUCT", "code": "0x01", "kernel": "int8_dot"},
                {"name": "OP_RELU", "code": "0x02", "kernel": None},
                {"name": "OP_MATMUL_4X4", "code": "0x03", "kernel": None},
            ],
        },
        "registers": [
            {"name": "REG_DEV_ID", "offset": "0x00", "access": "RO", "default": "0x20260820", "role": "id", "desc": "Chip Hardware ID"},
            {"name": "REG_ARCH_INFO", "offset": "0x04", "access": "RO", "default": "0x010005DC", "role": "info", "desc": "Upper16: MACs(256), Lower16: MHz(1500)"},
            {"name": "REG_CTRL", "offset": "0x08", "access": "RW", "default": "0x00000000", "role": "ctrl", "desc": "Bit0: START, Bit1: RESET, Bit2: IRQ_EN",
             "bits": {"CTRL_START": 0, "CTRL_RESET": 1, "CTRL_IRQ_EN": 2}},
            {"name": "REG_STATUS", "offset": "0x0C", "access": "RO", "default": "0x00000000", "role": "status", "desc": "Bit0: BUSY, Bit1: DONE, Bit2: ERR",
             "bits": {"STAT_BUSY": 0, "STAT_DONE": 1, "STAT_ERR": 2}},
            {"name": "REG_OP_TYPE", "offset": "0x10", "access": "RW", "default": "0x00000000", "role": "opcode", "desc": "Selected AI Operator Opcode"},
            {"name": "REG_SRC_A_OFF", "offset": "0x14", "access": "RW", "default": "0x00000000", "role": "src_a", "desc": "BAR2 Offset for Input Tensor A"},
            {"name": "REG_SRC_B_OFF", "offset": "0x18", "access": "RW", "default": "0x00000000", "role": "src_b", "desc": "BAR2 Offset for Input Tensor B / Weights"},
            {"name": "REG_DST_OFF", "offset": "0x1C", "access": "RW", "default": "0x00000000", "role": "dst", "desc": "BAR2 Offset for Output Tensor"},
            {"name": "REG_VEC_LEN", "offset": "0x20", "access": "RW", "default": "0x00000000", "role": "len", "desc": "Vector / Element Length"},
            {"name": "REG_EXEC_CYCLES", "offset": "0x24", "access": "RO", "default": "0x00000000", "role": "cycles", "desc": "Simulated Hardware Execution Cycles"},
        ],
        "bitfields": {
            "CTRL_START": "0x01",
            "CTRL_RESET": "0x02",
            "CTRL_IRQ_EN": "0x04",
            "STAT_BUSY": "0x01",
            "STAT_DONE": "0x02",
            "STAT_ERR": "0x04",
        },
    }


def _legacy_v2_recipe() -> dict:
    """In-memory Recipe 1.1 doorbell profile paired with _legacy_v2_spec."""
    return {
        "schema_version": "1.1",
        "profile_name": "h20_lite",
        "device_node": "/dev/vnpu0",
        "description": "Legacy doorbell recipe fixture",
        "templates": {
            "doorbell": {
                "steps": [
                    {"action": "write_hw_op", "register": "REG_OP_TYPE"},
                    {"action": "write_arg", "register": "REG_SRC_A_OFF", "arg": "src_a"},
                    {"action": "write_arg", "register": "REG_SRC_B_OFF", "arg": "src_b"},
                    {"action": "write_arg", "register": "REG_DST_OFF", "arg": "dst"},
                    {"action": "write_arg", "register": "REG_VEC_LEN", "arg": "len"},
                    {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_START"]},
                    {"action": "poll_any", "register": "REG_STATUS", "bits": ["STAT_DONE", "STAT_ERR"], "max_iterations": 10000},
                    {"action": "read_result", "register": "REG_STATUS", "result": "status"},
                    {"action": "read_result", "register": "REG_EXEC_CYCLES", "result": "cycles"},
                    {"action": "end"},
                ]
            }
        },
        "lifecycle": {
            "probe": [
                {"action": "read_expect", "register": "REG_DEV_ID", "mask": "0xFFFFFFFF", "expected": "default"},
                {"action": "end"},
            ],
            "init": [],
            "reset": [
                {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_RESET"]},
                {"action": "end"},
            ],
            "shutdown": [
                {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_RESET"]},
                {"action": "end"},
            ],
        },
        "operations": [
            {"logical_op": "NOP", "hw_op": "OP_NOP", "template": "doorbell"},
            {"logical_op": "INT8_DOT", "hw_op": "OP_INT8_DOT_PRODUCT", "template": "doorbell"},
        ],
    }


def _dump(spec: dict) -> Path:
    tmp = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    )
    json.dump(spec, tmp)
    tmp.close()
    return Path(tmp.name)


def _errors(spec: dict) -> list[str]:
    path = _dump(spec)
    try:
        normalized = schema.normalize(schema.load_raw(path))
        return schema.validate(normalized)
    finally:
        path.unlink(missing_ok=True)


class TestSchemaValidate(unittest.TestCase):
    def test_t_gen_08_h20_and_tiny_mlp_validate_ok(self):
        h20 = schema.load_and_validate(SPEC)
        tiny = schema.load_and_validate(TINY)
        self.assertEqual(h20["qemu_device_name"], "vnpu-pci")
        self.assertEqual(tiny["qemu_device_name"], "vnpu-tiny-mlp")
        proc = subprocess.run(
            [sys.executable, str(GEN), "validate", "--spec", str(SPEC)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[OK]", proc.stdout)

    def test_t_gen_09_missing_required_role(self):
        spec = _legacy_v2_spec()
        spec["registers"] = [r for r in spec["registers"] if r["role"] != "opcode"]
        errs = _errors(spec)
        self.assertTrue(any("opcode" in e and "missing" in e for e in errs), errs)

    def test_t_gen_10_duplicate_offset(self):
        spec = _load()
        spec["registers"][4]["offset"] = spec["registers"][3]["offset"]
        errs = _errors(spec)
        self.assertTrue(any("duplicate" in e and "offset" in e for e in errs), errs)

    def test_t_gen_11_unaligned_offset(self):
        spec = _load()
        spec["registers"][4]["offset"] = "0x12"
        errs = _errors(spec)
        self.assertTrue(any("not 4-byte aligned" in e for e in errs), errs)

    def test_t_gen_12_bar0_not_power_of_two(self):
        spec = _load()
        spec["pcie"]["bar0_mmio_size_bytes"] = 3000
        errs = _errors(spec)
        self.assertTrue(any("bar0_mmio_size_bytes" in e for e in errs), errs)

    def test_t_gen_13_unknown_kernel(self):
        spec = _load()
        spec["compute_arch"]["supported_ops"][0]["kernel"] = "fft"
        errs = _errors(spec)
        self.assertTrue(any("kernel 'fft'" in e or 'kernel "fft"' in e for e in errs), errs)

    def test_t_gen_14_duplicate_opcode(self):
        spec = _load()
        spec["compute_arch"]["supported_ops"][2]["code"] = "0x01"
        errs = _errors(spec)
        self.assertTrue(any("duplicates" in e and "code" in e for e in errs), errs)

    def test_t_gen_15_duplicate_role(self):
        spec = _load()
        spec["registers"][5]["role"] = "ctrl"
        errs = _errors(spec)
        self.assertTrue(any("role 'ctrl' already used" in e for e in errs), errs)

    def test_t_gen_16_bit_out_of_range(self):
        spec = _load()
        spec["registers"][2]["bits"]["CTRL_START"] = 32
        errs = _errors(spec)
        self.assertTrue(any("not in 0..31" in e for e in errs), errs)

    def test_t_gen_17_binary_kernel_needs_src_b(self):
        spec = _legacy_v2_spec()
        spec["registers"] = [r for r in spec["registers"] if r["role"] != "src_b"]
        errs = _errors(spec)
        self.assertTrue(any("src_b" in e for e in errs), errs)

    def test_t_gen_18_validate_cli_rejects_illegal_spec(self):
        spec = _load()
        spec["registers"][0]["offset"] = "0x01"
        path = _dump(spec)
        try:
            proc = subprocess.run(
                [sys.executable, str(GEN), "validate", "--spec", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not 4-byte aligned", proc.stderr)

    def test_t_gen_19_normalize_infers_roles_from_legacy_names(self):
        spec = _legacy_v2_spec()
        for reg in spec["registers"]:
            reg.pop("role", None)
            reg.pop("bits", None)
        for op in spec["compute_arch"]["supported_ops"]:
            op.pop("kernel", None)
        path = _dump(spec)
        try:
            loaded = schema.load_and_validate(path)
        finally:
            path.unlink(missing_ok=True)
        roles = {r["role"] for r in loaded["registers"]}
        self.assertIn("id", roles)
        self.assertIn("ctrl", roles)
        nop = next(
            o for o in loaded["compute_arch"]["supported_ops"] if o["name"] == "OP_NOP"
        )
        relu = next(
            o
            for o in loaded["compute_arch"]["supported_ops"]
            if o["name"] == "OP_RELU"
        )
        self.assertEqual(nop["kernel"], "nop")
        self.assertIsNone(relu["kernel"])

    def test_schema_version_and_unknown_fields_are_strict(self):
        spec = _load()
        spec.pop("schema_version")
        spec["pcie"]["vendro_id"] = "0x1234"
        errs = _errors(spec)
        self.assertTrue(any("schema_version" in e for e in errs), errs)
        self.assertTrue(any("pcie.vendro_id: unknown field" in e for e in errs), errs)

    def test_logical_op_is_rejected_on_the_hardware_spec(self):
        spec = _load()
        self.assertNotIn("logical_op", spec["compute_arch"]["supported_ops"][0])
        spec["compute_arch"]["supported_ops"][0]["logical_op"] = "NOP"
        errs = _errors(spec)
        self.assertTrue(
            any("logical_op: unknown field" in error for error in errs), errs
        )
        normalized = schema.normalize(_load())
        for op in normalized["compute_arch"]["supported_ops"]:
            self.assertNotIn("logical_op", op)

    def test_contract_id_ignores_prose_but_tracks_behavior(self):
        spec = schema.load_and_validate(SPEC)
        original = schema.contract_id(spec)
        prose = json.loads(json.dumps(spec))
        prose["description"] = "different prose"
        prose["registers"][0]["desc"] = "different register prose"
        self.assertEqual(original, schema.contract_id(prose))
        behavior = json.loads(json.dumps(spec))
        behavior["compute_arch"]["supported_ops"][1]["code"] = "0x7e"
        self.assertNotEqual(original, schema.contract_id(behavior))

    def test_generated_symbol_names_require_ascii_c_identifiers(self):
        spec = _legacy_v2_spec()
        spec["chip_name"] = "9\u82af\u7247"
        spec["registers"][0]["name"] = "REG_BAD);"
        spec["compute_arch"]["supported_ops"][0]["name"] = "OP-NOP"
        spec["registers"][2]["bits"]["CTRL_START);"] = 7
        spec["bitfields"]["STAT-DONE"] = "0x08"
        errs = _errors(spec)
        for field in (
            "chip_name",
            "registers[0].name",
            "supported_ops[0].name",
            "CTRL_START);",
            "STAT-DONE",
        ):
            self.assertTrue(any(field in error for error in errs), (field, errs))

    def test_duplicate_register_names_are_rejected(self):
        spec = _load()
        spec["registers"][1]["name"] = spec["registers"][0]["name"]
        errs = _errors(spec)
        self.assertTrue(
            any("registers[1].name" in error and "duplicates" in error for error in errs),
            errs,
        )

    def test_c_string_fields_and_uint32_values_are_validated(self):
        spec = _load()
        spec["device_node"] = '/dev/vnpu0"; system("bad")'
        spec["description"] = {"not": "text"}
        spec["registers"][0]["desc"] = 7
        spec["registers"][1]["default"] = 0x100000000
        spec["compute_arch"]["supported_ops"][0]["code"] = -1
        errs = _errors(spec)
        for field in ("device_node", "description", ".desc", ".default", ".code"):
            self.assertTrue(any(field in error for error in errs), (field, errs))

    def test_renderer_escapes_description_and_comment_prose(self):
        spec = schema.normalize(_load())
        spec["description"] = 'quote " slash \\ newline\ncafé'
        spec["registers"][0]["desc"] = "bad */\nnext"
        self.assertEqual(schema.validate(spec), [])
        c_source = gen_vchip.generate_vnpu_pci_c(spec)
        header = gen_vchip.generate_header(spec)
        self.assertIn(
            'dc->desc = "quote \\" slash \\\\ newline\\012caf\\303\\251";',
            c_source,
        )
        self.assertNotIn("bad */", header)
        self.assertIn(r"bad * /\012next", header)

    def test_python_only_or_malformed_integer_literals_are_rejected(self):
        spec = _load()
        spec["pcie"]["revision_id"] = "0x0_1"
        spec["registers"][0]["default"] = "08"
        errs = _errors(spec)
        self.assertTrue(
            any("pcie.revision_id: invalid ASCII integer literal" in e for e in errs),
            errs,
        )
        self.assertTrue(
            any(".default: invalid ASCII integer literal" in e for e in errs), errs
        )

    def test_generate_rejects_malicious_names_before_writing(self):
        spec = _load()
        spec["chip_name"] = '9_BAD");'
        spec["device_node"] = '/dev/x";'
        with tempfile.TemporaryDirectory() as directory:
            directory_path = Path(directory)
            spec_path = directory_path / "spec.json"
            outputs = [
                directory_path / "hw.h",
                directory_path / "device.c",
            ]
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(GEN),
                    "generate",
                    "--spec",
                    str(spec_path),
                    "--header-out",
                    str(outputs[0]),
                    "--qemu-c-out",
                    str(outputs[1]),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("ASCII C identifier", proc.stderr)
            self.assertIn("device_node", proc.stderr)
            self.assertFalse(any(path.exists() for path in outputs))


class TestGenerateWalksSpec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for spec in (SPEC, TINY):
            proc = subprocess.run(
                [sys.executable, str(GEN), "generate", "--spec", str(spec)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr or proc.stdout)
        cls.h20_c = (QEMU_GEN / "vnpu_h20_lite.c").read_text(encoding="utf-8")
        cls.tiny_c = (QEMU_GEN / "vnpu_tiny_mlp.c").read_text(encoding="utf-8")
        cls.tiny_h = (QEMU_GEN / "vnpu_tiny_mlp_hw_defs.h").read_text(encoding="utf-8")

    def test_t_gen_20_no_chip_placeholder(self):
        self.assertNotIn("@@CHIP@@", self.h20_c)
        self.assertNotIn("@@CHIP@@", self.tiny_c)

    def test_t_gen_21_h20_walks_registers_and_delegates_compute_to_model(self):
        spec = json.loads(SPEC.read_text(encoding="utf-8"))
        for reg in spec["registers"]:
            self.assertIn(f"VNPU_H20_LITE_{reg['name']}_OFFSET", self.h20_c)
            self.assertIn(f"on_{reg['name'].lower()}_read", self.h20_c)
            if reg["access"] != "RO":
                self.assertIn(f"on_{reg['name'].lower()}_write", self.h20_c)
        for banned in (
            "VNPU_H20_LITE_OP_NOP",
            "VNPU_H20_LITE_OP_INT8_DOT_PRODUCT",
            "VNPU_H20_LITE_OP_RELU",
            "VNPU_H20_LITE_OP_MATMUL_4X4",
            "VNPU_H20_LITE_BAR2_RESERVED_OFFSET",
            "ldl_le_p",
            "pending_desc",
        ):
            self.assertNotIn(banned, self.h20_c, banned)
        self.assertIn("msi_init", self.h20_c)
        self.assertIn("msi_notify", self.h20_c)
        self.assertIn("QEMU_CLOCK_VIRTUAL", self.h20_c)
        self.assertIn("vnpu_h20_lite_schedule_complete", self.h20_c)
        self.assertIn("vnpu_h20_lite_finish", self.h20_c)

        h20_model = (
            ROOT / "qemu" / "device" / "models" / "h20_lite" / "vnpu_h20_lite_model.c"
        ).read_text(encoding="utf-8")
        for op in (
            "VNPU_H20_LITE_OP_NOP",
            "VNPU_H20_LITE_OP_INT8_DOT_PRODUCT",
            "VNPU_H20_LITE_OP_RELU",
            "VNPU_H20_LITE_OP_MATMUL_4X4",
        ):
            self.assertIn(op, h20_model, op)
        dot_section = h20_model.split("if (op == VNPU_H20_LITE_OP_INT8_DOT_PRODUCT)", 1)[1].split(
            "if (op == VNPU_H20_LITE_OP_RELU)", 1
        )[0]
        self.assertIn("uint32_t acc = 0;", dot_section)
        self.assertIn("acc += (uint32_t)product;", dot_section)
        self.assertNotRegex(dot_section, r"\bint32_t\s+acc\b")

        null_c = gen_vchip.generate_vnpu_pci_c(_legacy_v2_spec())
        self.assertNotIn("VNPU_H20_LITE_OP_RELU", null_c)
        self.assertNotIn("VNPU_H20_LITE_OP_MATMUL_4X4", null_c)

    def test_t_gen_22_tiny_mlp_is_a_different_device(self):
        self.assertIn('TYPE_VNPU_TINY_MLP "vnpu-tiny-mlp"', self.tiny_c)
        self.assertIn("VNPU_TINY_MLP_VENDOR_ID", self.tiny_c)
        self.assertIn("VNPU_TINY_MLP_REG_CMD_OFFSET", self.tiny_c)
        self.assertIn("VNPU_TINY_MLP_REG_SCRATCH0_OFFSET", self.tiny_c)
        self.assertIn("vnpu_tiny_mlp_register_model", self.tiny_c)
        self.assertIn("on_reg_cmd_write", self.tiny_c)
        self.assertNotIn("VNPU_TINY_MLP_OP_RELU", self.tiny_c)
        self.assertNotIn("VNPU_TINY_MLP_OP_MATMUL_4X4", self.tiny_c)
        self.assertIn("#define VNPU_TINY_MLP_CTRL_START_BITMASK  0x10", self.tiny_h)
        self.assertIn("#define VNPU_TINY_MLP_STAT_DONE_BITMASK  0x100", self.tiny_h)
        self.assertIn("#define VNPU_TINY_MLP_DEVICE_ID        0x8030", self.tiny_h)
        self.assertIn("on_reg_cmd_write", self.tiny_h)
        self.assertIn("on_reg_scratch0_write", self.tiny_h)
        self.assertNotIn("REG_CTRL_OFFSET", self.tiny_h)

    def test_t_gen_23_backend_is_data_and_core_is_shared(self):
        h20 = (
            ROOT / "qnx" / "driver" / "generated" / "h20_lite_backend.c"
        ).read_text(encoding="utf-8")
        mlp = (
            ROOT / "qnx" / "driver" / "generated" / "tiny_mlp_backend.c"
        ).read_text(encoding="utf-8")
        core = (ROOT / "qnx" / "driver" / "core" / "vnpu_resmgr.c").read_text(
            encoding="utf-8"
        )
        engine = (ROOT / "qnx" / "driver" / "core" / "vnpu_engine.c").read_text(
            encoding="utf-8"
        )
        makefile = (ROOT / "qnx" / "driver" / "Makefile").read_text(encoding="utf-8")
        self.assertIn("/dev/vnpu0", h20)
        self.assertIn("0x8020u", h20)
        self.assertIn("{ VNPU_STEP_WRITE_DESCRIPTOR, 0, 0x28u, 0x1u, 0x0u, 0u },", h20)
        self.assertIn("{ VNPU_STEP_WAIT_IRQ, 0, 0x2cu, 0x0u, 0x3u, 1000u },", h20)
        self.assertIn(".submission = VNPU_SUBMISSION_BAR2_DESCRIPTOR", h20)
        self.assertIn(".completion = VNPU_COMPLETION_MSI", h20)
        self.assertIn("/dev/vnpu_mlp0", mlp)
        self.assertIn("0x8030u", mlp)
        tiny_dot = _op_code(json.loads(TINY.read_text(encoding="utf-8")), "OP_INT8_DOT_PRODUCT")
        self.assertIn(
            f"{{ VNPU_STEP_WRITE_HW_OP, 0, 0x10u, 0x{tiny_dot:x}u, 0x0u, 0u }},",
            mlp,
        )
        self.assertIn("{ VNPU_STEP_WRITE_HW_OP, 0, 0x10u, 0x20u, 0x0u, 0u },", mlp)
        self.assertIn(
            "{ VNPU_STEP_READ_EXPECT, 0, 0x0u, 0x20260820u, 0xffffffffu, 0u },", h20
        )
        self.assertIn(
            "{ VNPU_STEP_READ_EXPECT, 0, 0x0u, 0x544d4c50u, 0xffffffffu, 0u },", mlp
        )
        self.assertIn("{ VNPU_STEP_SET_BITS, 0, 0x8u, 0x0u, 0x2u, 0u },", h20)
        self.assertIn("{ VNPU_STEP_SET_BITS, 0, 0x4u, 0x0u, 0x1u, 0u },", mlp)
        self.assertIn(
            "{ VNPU_STEP_READ_RESULT, VNPU_RESULT_STATUS, 0xcu, 0x4u, 0x2u, 0u },",
            h20,
        )
        self.assertIn(
            "{ VNPU_STEP_READ_RESULT, VNPU_RESULT_CYCLES, 0x24u, 0x0u, 0x0u, 0u },",
            h20,
        )
        self.assertIn(
            "{ VNPU_STEP_READ_RESULT, VNPU_RESULT_STATUS, 0x8u, 0x10u, 0x100u, 0u },",
            mlp,
        )
        self.assertIn(
            "{ VNPU_STEP_READ_RESULT, VNPU_RESULT_CYCLES, 0x2cu, 0x0u, 0x0u, 0u },",
            mlp,
        )
        self.assertNotIn("doorbell", h20)
        self.assertNotIn("doorbell", mlp)
        self.assertIn(".probe_steps = h20_lite_probe_steps", h20)
        self.assertIn(".init_steps = h20_lite_init_steps", h20)
        stop = core.split("static void *stop_thread", 1)[1].split("static int arm_stop", 1)[0]
        self.assertNotIn("vnpu_bar0_", stop)
        self.assertNotIn("vnpu_engine_execute", stop)
        self.assertIn("MsgSendPulse", stop)
        self.assertIn("dispatch_unblock", stop)
        # Lifecycle order is bring_up's. The recovery path reuses reset and init
        # earlier in the file, so measure inside bring_up.
        bring_order = core.split("static int bring_up", 1)[1].split("int main", 1)[0]
        self.assertLess(
            bring_order.index("vnpu_backend.probe_steps"),
            bring_order.index("vnpu_backend.reset_steps"),
        )
        self.assertLess(
            bring_order.index("vnpu_backend.reset_steps"),
            bring_order.index("vnpu_backend.init_steps"),
        )
        self.assertIn("if (shutdown_done)", core)
        self.assertIn("if (!probe_passed)", core)
        self.assertIn("PROBE PASS", core)
        self.assertIn("SHUTDOWN PASS", core)
        bring = core.split("static int bring_up", 1)[1].split("int main", 1)[0]
        before_arm = bring.split("probe_passed = 1", 1)[0]
        self.assertIn("vnpu_backend.probe_steps", before_arm)
        self.assertIn("return -1", before_arm)
        self.assertNotIn("reset_steps", before_arm)
        self.assertNotIn("init_steps", before_arm)
        self.assertNotIn("shutdown_steps", before_arm)
        self.assertNotIn("SHUTDOWN PASS", before_arm)
        self.assertLess(bring.index("probe_passed = 1"), bring.index("reset_steps"))
        shutdown = core.split("static int shutdown_once", 1)[1].split(
            "static int stop_pulse", 1
        )[0]
        self.assertLess(shutdown.index("if (!probe_passed)"), shutdown.index("shutdown_steps"))
        self.assertLess(shutdown.index("shutdown_steps"), shutdown.index("SHUTDOWN PASS"))
        self.assertLess(
            shutdown.index("SHUTDOWN PASS"),
            shutdown.index("publish_shutdown_marker()"),
        )
        arm = core.split("static int arm_stop", 1)[1].split(
            "static void block_stop_signals", 1
        )[0]
        create = arm.split("pthread_create", 1)[1].split("pthread_detach", 1)[0]
        self.assertIn("strerror(created)", create)
        self.assertNotIn("perror", create)
        self.assertNotIn("errno", create)
        for banned in (
            "resmgr_attach",
            "dispatch_create",
            "mmap_device_memory",
            "pci_device_attach",
            "iofunc_",
            "DCMD_VNPU_",
            "int main",
            "VNPU_H20_LITE_",
            "VNPU_TINY_MLP_",
        ):
            self.assertNotIn(banned, h20, banned)
            self.assertNotIn(banned, mlp, banned)
        for banned in (
            "VNPU_H20",
            "VNPU_TINY",
            "0x8020",
            "0x8030",
            "/dev/vnpu0",
            "/dev/vnpu_mlp0",
            "REG_OP_TYPE",
            "REG_OPCODE",
            "10000",
        ):
            self.assertNotIn(banned, core, banned)
            self.assertNotIn(banned, engine, banned)
        submit = core.split("DCMD_VNPU_SUBMIT_OP", 1)[1].split("default:", 1)[0]
        self.assertLess(submit.index("msg->i.nbytes"), submit.index("submit->logical_op"))
        self.assertLess(submit.index("return ENOTSUP"), submit.index("vnpu_engine_execute"))
        self.assertLess(submit.index("vnpu_engine_execute"), submit.index("VNPU_STATUS_ERROR"))
        self.assertLess(submit.index("VNPU_STATUS_DONE"), submit.index("return EIO"))
        devctl_body = core.split("switch (msg->i.dcmd)", 1)[1].split("default:", 1)[0]
        for command, use in (
            ("DCMD_VNPU_QUERY_CAPS", "memset(caps"),
            ("DCMD_VNPU_READ32", "mmio->off"),
            ("DCMD_VNPU_WRITE32", "mmio->off"),
            ("DCMD_VNPU_SRAM_WR", "sram->len"),
            ("DCMD_VNPU_SRAM_RD", "sram->len"),
            ("DCMD_VNPU_SUBMIT_OP", "submit->logical_op"),
        ):
            section = devctl_body.split(f"case {command}:", 1)[1]
            self.assertLess(section.index("msg->i.nbytes"), section.index(use), command)
        self.assertIn("iofunc_attr_init(&attr, S_IFCHR | 0660, NULL, NULL);", core)
        self.assertIn("munmap_device_memory", core)
        self.assertIn("pci_device_detach", core)
        main = core.split("int main(void)", 1)[1]
        self.assertLess(main.index("clear_shutdown_marker();"), main.index("map_bars()"))
        self.assertLess(main.rindex("shutdown_once();"), main.rindex("release_mappings();"))
        self.assertIn("$(CORE_SRC) $(H20_BACKEND)", makefile)
        self.assertIn("$(CORE_SRC) $(MLP_BACKEND)", makefile)
        self.assertNotIn("h20_lite_resmgr", makefile)
        self.assertNotIn("tiny_mlp_resmgr", makefile)

    def test_manifest_and_check_mode_are_deterministic(self):
        manifest_path = ROOT / "chips" / "h20_lite" / "generated" / "manifest.json"
        first = manifest_path.read_bytes()
        manifest = json.loads(first)
        spec = schema.load_and_validate(SPEC)
        profile = json.loads((SPEC.parent / "recipe.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["hardware_contract_id"], schema.contract_id(spec))
        self.assertEqual(manifest["recipe_profile_id"], recipe.profile_id(profile))
        self.assertEqual(manifest["combined_backend_id"], recipe.combined_id(spec, profile))
        self.assertEqual(manifest["source_spec"], "chips/h20_lite/spec.json")
        self.assertEqual(manifest["source_recipe"], "chips/h20_lite/recipe.json")
        self.assertIn("qnx/driver/generated/h20_lite_backend.c", manifest["generated_outputs"])
        self.assertNotIn("qnx/driver/vnpu_resmgr.c", manifest["generated_outputs"])
        proc = subprocess.run(
            [sys.executable, str(GEN), "generate", "--spec", str(SPEC), "--check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(first, manifest_path.read_bytes())

        generated = ROOT / "qnx" / "driver" / "generated" / "h20_lite_backend.c"
        original = generated.read_text(encoding="utf-8")
        generated.write_text(original + "/* stale */\n", encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, str(GEN), "generate", "--spec", str(SPEC), "--check"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("qnx/driver/generated/h20_lite_backend.c", proc.stderr)
            self.assertNotIn(str(generated), proc.stderr)
            for line in proc.stderr.splitlines():
                self.assertFalse(line.startswith("  /"), line)
            self.assertTrue(generated.read_text(encoding="utf-8").endswith("/* stale */\n"))
        finally:
            generated.write_text(original, encoding="utf-8")

    def test_atomic_write_preserves_old_file_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "artifact.c"
            target.write_text("old\n", encoding="utf-8")
            with mock.patch.object(
                gen_vchip.os, "replace", side_effect=OSError("injected")
            ):
                with self.assertRaises(OSError):
                    gen_vchip.write_text(str(target), "new\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "old\n")
            self.assertEqual(list(Path(directory).iterdir()), [target])

    def test_manifest_lists_canonical_outputs_per_chip(self):
        expected = {
            "h20_lite": [
                "chips/h20_lite/generated/manifest.json",
                "qemu/device/generated/vnpu_h20_lite.c",
                "qemu/device/generated/vnpu_h20_lite_hw_defs.h",
                "qnx/driver/generated/h20_lite_backend.c",
                "qnx/driver/generated/h20_lite_backend.h",
                "qnx/driver/generated/h20_lite_devctl.h",
                "qnx/driver/vnpu_devctl.h",
            ],
            "tiny_mlp": [
                "chips/tiny_mlp/generated/manifest.json",
                "qemu/device/generated/vnpu_tiny_mlp.c",
                "qemu/device/generated/vnpu_tiny_mlp_hw_defs.h",
                "qnx/driver/generated/tiny_mlp_backend.c",
                "qnx/driver/generated/tiny_mlp_backend.h",
                "qnx/driver/generated/tiny_mlp_devctl.h",
            ],
        }
        for stem, outputs in expected.items():
            chip_gen = ROOT / "chips" / stem / "generated"
            manifest = json.loads((chip_gen / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["generated_outputs"], outputs, stem)
            for rel in outputs:
                self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertEqual(sorted(p.name for p in chip_gen.iterdir()), ["manifest.json"])
        self.assertIn('TYPE_VNPU_PCI "vnpu-pci"', self.h20_c)
        self.assertIn('#include "vnpu_h20_lite_hw_defs.h"', self.h20_c)
        self.assertIn('#include "vnpu_tiny_mlp_hw_defs.h"', self.tiny_c)

    def test_check_reports_obsolete_and_generate_removes_only_known_paths(self):
        planted = {
            ROOT / "chips" / "h20_lite" / "generated" / "hw_defs.h": "old\n",
            ROOT / "chips" / "h20_lite" / "generated" / "drv_defs.h": "old\n",
            ROOT / "qemu" / "device" / "vnpu_pci.c": "old\n",
            ROOT / "qemu" / "device" / "hw_defs.h": "old\n",
        }
        shipped_models = [
            ROOT / "qemu" / "device" / "models" / "h20_lite" / "vnpu_h20_lite_model.c",
            ROOT / "qemu" / "device" / "models" / "tiny_mlp" / "vnpu_tiny_mlp_model.c",
        ]
        keep_tmp = [
            ROOT / "qemu" / "device" / "vnpu_pci_model.c",
            ROOT / "qemu" / "device" / "generated" / "vnpu_h20_lite_model.c",
            ROOT / "qemu" / "device" / "models" / "h20_lite" / "vnpu_h20_lite_model_extra.c",
        ]
        for path in planted:
            self.assertFalse(path.exists(), path)
        for path in keep_tmp:
            self.assertFalse(path.exists(), path)
        model_snapshots = {
            path: path.read_bytes() for path in shipped_models
        }
        command = [sys.executable, str(GEN), "generate", "--spec", str(SPEC)]
        try:
            for path, text in planted.items():
                path.write_text(text, encoding="utf-8")
            for path in keep_tmp:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("/* extra model */\n", encoding="utf-8")
            proc = subprocess.run(
                command + ["--check"], cwd=ROOT, capture_output=True, text=True, check=False
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("[OBSOLETE]", proc.stderr)
            for path in planted:
                self.assertIn(path.relative_to(ROOT).as_posix(), proc.stderr)
                self.assertTrue(path.is_file(), path)
            self.assertNotIn("_model", proc.stderr)

            proc = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for path in planted:
                self.assertFalse(path.exists(), path)
            for path in keep_tmp:
                self.assertTrue(path.is_file(), path)
            for path, original in model_snapshots.items():
                self.assertEqual(path.read_bytes(), original, path)
        finally:
            for path in list(planted) + keep_tmp:
                path.unlink(missing_ok=True)
        proc = subprocess.run(
            command + ["--check"], cwd=ROOT, capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_temporary_spec_never_removes_repo_paths(self):
        self.assertEqual(
            gen_vchip.known_obsolete_outputs(
                schema.load_and_validate(SPEC), Path(tempfile.gettempdir()) / "x" / "spec.json"
            ),
            [],
        )

    def _fake_qemu(self, directory: str, meson_extra: str = "") -> Path:
        qemu = Path(directory)
        misc = qemu / "hw" / "misc"
        misc.mkdir(parents=True)
        (misc / "meson.build").write_text(
            "system_ss.add(when: 'CONFIG_EDU', if_true: files('edu.c'))\n" + meson_extra,
            encoding="utf-8",
        )
        return qemu

    def _install(self, qemu: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable, str(GEN), "install-qemu",
                "--qemu-dir", str(qemu), "--no-generate",
            ],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_install_qemu_is_idempotent_and_cleans_legacy_names(self):
        old_block = (
            "\n# --- qnx-vnpu-gen begin ---\n"
            "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_pci.c'))\n"
            "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_tiny_mlp.c'))\n"
            "# --- qnx-vnpu-gen end ---\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            qemu = self._fake_qemu(directory, old_block)
            misc = qemu / "hw" / "misc"
            for legacy in ("vnpu_pci.c", "hw_defs.h", "vnpu_tiny_mlp_hw_defs.h", "vnpu_tiny_mlp.c"):
                (misc / legacy).write_text("legacy\n", encoding="utf-8")
            (misc / "edu.c").write_text("stock\n", encoding="utf-8")
            proc = self._install(qemu)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            first = {
                path.relative_to(qemu): path.read_bytes()
                for path in sorted(misc.iterdir())
            }
            self.assertEqual(
                sorted(path.name for path in misc.iterdir()),
                [
                    "edu.c",
                    "meson.build",
                    "vnpu_h20_lite.c",
                    "vnpu_h20_lite_hw_defs.h",
                    "vnpu_h20_lite_model.c",
                    "vnpu_tiny_mlp.c",
                    "vnpu_tiny_mlp_hw_defs.h",
                    "vnpu_tiny_mlp_model.c",
                ],
            )
            self.assertEqual(
                (misc / "vnpu_tiny_mlp_hw_defs.h").read_bytes(),
                (QEMU_GEN / "vnpu_tiny_mlp_hw_defs.h").read_bytes(),
            )
            meson = (misc / "meson.build").read_text(encoding="utf-8")
            self.assertIn(
                "# --- qnx-vnpu-gen begin ---\n"
                "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_h20_lite.c'))\n"
                "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_h20_lite_model.c'))\n"
                "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_tiny_mlp.c'))\n"
                "system_ss.add(when: 'CONFIG_PCI', if_true: files('vnpu_tiny_mlp_model.c'))\n"
                "# --- qnx-vnpu-gen end ---\n",
                meson,
            )
            self.assertEqual(meson.count("qnx-vnpu-gen begin"), 1)
            self.assertNotIn("vnpu_pci.c", meson)
            proc = self._install(qemu)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            second = {
                path.relative_to(qemu): path.read_bytes()
                for path in sorted(misc.iterdir())
            }
            self.assertEqual(first, second)

    def test_install_qemu_collects_models_and_rejects_basename_conflicts(self):
        models_dir = ROOT / "qemu" / "device" / "models"
        h20_model = models_dir / "h20_lite" / "vnpu_h20_lite_model.c"
        mlp_model = models_dir / "tiny_mlp" / "vnpu_tiny_mlp_model.c"
        extra_model = models_dir / "h20_lite" / "vnpu_h20_lite_model_extra.c"
        clash = models_dir / "clash" / "vnpu_h20_lite.c"
        self.assertTrue(h20_model.is_file())
        self.assertTrue(mlp_model.is_file())
        self.assertFalse(extra_model.exists())
        self.assertFalse(clash.exists())
        try:
            with tempfile.TemporaryDirectory() as directory:
                qemu = self._fake_qemu(directory)
                proc = self._install(qemu)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                misc = qemu / "hw" / "misc"
                self.assertTrue((misc / "vnpu_h20_lite_model.c").is_file())
                self.assertTrue((misc / "vnpu_tiny_mlp_model.c").is_file())
                meson = (misc / "meson.build").read_text(encoding="utf-8")
                names = re.findall(r"files\('([^']+)'\)", meson.split("qnx-vnpu-gen begin", 1)[1])
                self.assertEqual(
                    names,
                    [
                        "vnpu_h20_lite.c",
                        "vnpu_h20_lite_model.c",
                        "vnpu_tiny_mlp.c",
                        "vnpu_tiny_mlp_model.c",
                    ],
                )

            # Additional model_*.c under the same chip directory is also collected.
            extra_model.write_text("/* extra model unit */\n", encoding="utf-8")
            with tempfile.TemporaryDirectory() as directory:
                qemu = self._fake_qemu(directory)
                proc = self._install(qemu)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                misc = qemu / "hw" / "misc"
                self.assertTrue((misc / "vnpu_h20_lite_model_extra.c").is_file())
                meson = (misc / "meson.build").read_text(encoding="utf-8")
                names = re.findall(r"files\('([^']+)'\)", meson.split("qnx-vnpu-gen begin", 1)[1])
                self.assertIn("vnpu_h20_lite_model_extra.c", names)
            extra_model.unlink()

            clash.parent.mkdir(parents=True, exist_ok=True)
            clash.write_text("/* clash */\n", encoding="utf-8")
            with tempfile.TemporaryDirectory() as directory:
                qemu = self._fake_qemu(directory)
                before = (qemu / "hw" / "misc" / "meson.build").read_bytes()
                proc = self._install(qemu)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("basename conflict", proc.stderr)
                self.assertIn("qemu/device/generated/vnpu_h20_lite.c", proc.stderr)
                self.assertIn("qemu/device/models/clash/vnpu_h20_lite.c", proc.stderr)
                self.assertEqual(
                    sorted(p.name for p in (qemu / "hw" / "misc").iterdir()), ["meson.build"]
                )
                self.assertEqual((qemu / "hw" / "misc" / "meson.build").read_bytes(), before)
        finally:
            extra_model.unlink(missing_ok=True)
            clash.unlink(missing_ok=True)
            if clash.parent.is_dir():
                clash.parent.rmdir()


def _recipe_errors(spec: dict, document: dict) -> list[str]:
    errors = recipe.validate_document(document)
    errors.extend(recipe.cross_validate(spec, document))
    return errors


def _h20_recipe() -> dict:
    return json.loads((SPEC.parent / "recipe.json").read_text(encoding="utf-8"))


def _minimal_recipe() -> dict:
    return {
        "schema_version": recipe.SCHEMA_VERSION,
        "profile_name": "unit_profile",
        "device_node": "/dev/vnpu0",
        "description": "unit",
        "templates": {},
        "lifecycle": {"probe": [], "init": [], "reset": [], "shutdown": []},
        "operations": [
            {
                "logical_op": "NOP",
                "hw_op": "OP_NOP",
                "steps": [
                    {
                        "action": "write_hw_op",
                        "register": "REG_OP_TYPE",
                        "hw_op": "OP_NOP",
                    },
                    {"action": "read_result", "register": "REG_STATUS", "result": "status"},
                    {"action": "end"},
                ],
            }
        ],
    }


class TestRecipeProfile(unittest.TestCase):
    def test_shipped_recipes_resolve_doorbell_constants(self):
        h20_spec = schema.load_and_validate(SPEC)
        tiny_spec = schema.load_and_validate(TINY)
        h20 = recipe.compile_backend(h20_spec, _h20_recipe())
        tiny = recipe.compile_backend(
            tiny_spec,
            json.loads((TINY.parent / "recipe.json").read_text(encoding="utf-8")),
        )
        h20_dot = next(op for op in h20["operations"] if op["logical_op"] == "INT8_DOT")
        tiny_dot = next(op for op in tiny["operations"] if op["logical_op"] == "INT8_DOT")
        h20_write = next(step for step in h20_dot["steps"] if step["op"] == "write_descriptor")
        tiny_write = next(step for step in tiny_dot["steps"] if step["op"] == "write_hw_op")
        h20_wait = next(step for step in h20_dot["steps"] if step["op"] == "wait_irq")
        tiny_start = next(step for step in tiny_dot["steps"] if step["op"] == "set_bits")
        self.assertEqual(h20_dot["hw_opcode"], 0x01)
        self.assertEqual((h20_write["reg_offset"], h20_write["imm_or_opcode"]), (0x28, 0x01))
        self.assertEqual((h20_wait["reg_offset"], h20_wait["bit_mask"]), (0x2C, 0x03))
        self.assertEqual(h20_wait["max_iterations"], 1000)
        h20_status = next(
            step for step in h20_dot["steps"]
            if step["op"] == "read_result" and step["aux"] == "status"
        )
        h20_cycles = next(
            step for step in h20_dot["steps"]
            if step["op"] == "read_result" and step["aux"] == "cycles"
        )
        tiny_status = next(
            step for step in tiny_dot["steps"]
            if step["op"] == "read_result" and step["aux"] == "status"
        )
        tiny_cycles = next(
            step for step in tiny_dot["steps"]
            if step["op"] == "read_result" and step["aux"] == "cycles"
        )
        self.assertEqual((h20_status["bit_mask"], h20_status["imm_or_opcode"]), (0x02, 0x04))
        self.assertEqual((h20_cycles["bit_mask"], h20_cycles["imm_or_opcode"]), (0, 0))
        self.assertEqual((tiny_status["bit_mask"], tiny_status["imm_or_opcode"]), (0x100, 0x10))
        self.assertEqual((tiny_cycles["bit_mask"], tiny_cycles["imm_or_opcode"]), (0, 0))
        self.assertEqual(
            [op["logical_op"] for op in h20["operations"]],
            ["INT8_DOT", "MATMUL_4X4", "NOP", "RELU"],
        )
        tiny_codes = _op_codes(tiny_spec)
        self.assertEqual(tiny_dot["hw_opcode"], tiny_codes["OP_INT8_DOT_PRODUCT"])
        self.assertEqual(
            (tiny_write["reg_offset"], tiny_write["imm_or_opcode"]),
            (0x10, tiny_codes["OP_INT8_DOT_PRODUCT"]),
        )
        self.assertEqual((tiny_start["reg_offset"], tiny_start["bit_mask"]), (0x04, 0x10))
        self.assertEqual(
            [op["hw_opcode"] for op in tiny["operations"]],
            [
                tiny_codes["OP_INT8_DOT_PRODUCT"],
                tiny_codes["OP_MATMUL_4X4"],
                tiny_codes["OP_NOP"],
                tiny_codes["OP_RELU"],
            ],
        )
        self.assertEqual(set(gen_vchip.STEP_C), set(recipe.ACTIONS))

        h20_text = (SPEC.parent / "recipe.json").read_text(encoding="utf-8")
        h20_doc = json.loads(h20_text)
        self.assertEqual(h20_doc["schema_version"], "2.0")
        self.assertEqual(h20_text.count('"write_descriptor"'), 1)
        self.assertEqual(h20_text.count('"wait_irq"'), 1)
        self.assertEqual(len(h20_doc["operations"]), 4)
        for operation in h20_doc["operations"]:
            self.assertEqual(operation["template"], "submit")
            self.assertNotIn("steps", operation)
        submit = h20_doc["templates"]["submit"]["steps"]
        write_desc = next(step for step in submit if step["action"] == "write_descriptor")
        self.assertNotIn("hw_op", write_desc)

        tiny_text = (TINY.parent / "recipe.json").read_text(encoding="utf-8")
        tiny_doc = json.loads(tiny_text)
        self.assertEqual(tiny_doc["schema_version"], "1.1")
        self.assertEqual(tiny_text.count('"write_hw_op"'), 1)
        self.assertEqual(tiny_text.count('"poll_any"'), 1)
        self.assertGreaterEqual(len(tiny_doc["operations"]), 2)
        for operation in tiny_doc["operations"]:
            self.assertEqual(operation["template"], "doorbell")
            self.assertNotIn("steps", operation)
        doorbell = tiny_doc["templates"]["doorbell"]["steps"]
        write_hw = next(step for step in doorbell if step["action"] == "write_hw_op")
        self.assertNotIn("hw_op", write_hw)

        for document in (h20_doc, tiny_doc):
            probe = document["lifecycle"]["probe"]
            self.assertEqual(probe[0]["action"], "read_expect")
            self.assertEqual(probe[0]["expected"], "default")
            self.assertEqual(document["lifecycle"]["reset"][0]["bits"], ["CTRL_RESET"])
        self.assertEqual(tiny_doc["lifecycle"]["shutdown"][0]["bits"], ["CTRL_RESET"])
        self.assertEqual(h20_doc["lifecycle"]["shutdown"][0]["bits"], ["CTRL_IRQ_EN"])
        self.assertEqual(h20_doc["lifecycle"]["shutdown"][1]["bits"], ["CTRL_RESET"])
        self.assertEqual(h20["probe"][0]["op"], "read_expect")
        self.assertEqual(h20["probe"][0]["imm_or_opcode"], 0x20260820)
        self.assertEqual(h20["probe"][0]["bit_mask"], 0xFFFFFFFF)
        self.assertEqual(h20["reset"][0]["bit_mask"], 0x02)
        self.assertEqual(h20["shutdown"][0]["op"], "clear_bits")
        self.assertEqual(h20["shutdown"][0]["bit_mask"], 0x04)
        self.assertEqual(h20["shutdown"][1]["bit_mask"], 0x02)
        self.assertEqual(h20["init"][0]["op"], "write_imm")
        self.assertEqual(h20["init"][1]["op"], "set_bits")
        self.assertEqual(tiny["probe"][0]["imm_or_opcode"], 0x544D4C50)
        self.assertEqual(tiny["reset"][0]["bit_mask"], 0x01)

    def test_ids_change_independently(self):
        spec = schema.load_and_validate(SPEC)
        document = _h20_recipe()
        hardware = schema.contract_id(spec)
        profile = recipe.profile_id(document)
        combined = recipe.combined_id(spec, document)

        prose_spec = json.loads(json.dumps(spec))
        prose_spec["description"] = "different prose"
        prose_spec["registers"][0]["desc"] = "different register prose"
        prose_recipe = json.loads(json.dumps(document))
        prose_recipe["description"] = "different recipe prose"
        prose_recipe["operations"].reverse()
        prose_recipe["templates"] = {
            key: prose_recipe["templates"][key]
            for key in reversed(list(prose_recipe["templates"]))
        }
        prose_recipe["lifecycle"] = {
            key: prose_recipe["lifecycle"][key]
            for key in reversed(list(prose_recipe["lifecycle"]))
        }
        for body in prose_recipe["templates"].values():
            for action in body["steps"]:
                if action.get("action") == "wait_irq":
                    action["timeout_ms"] = "0x3e8"
                    action["bits"].reverse()
                if action.get("action") == "read_expect":
                    action["mask"] = "0xFFFFFFFF"
        self.assertEqual(hardware, schema.contract_id(prose_spec))
        self.assertEqual(profile, recipe.profile_id(prose_recipe))
        self.assertEqual(combined, recipe.combined_id(prose_spec, prose_recipe))

        moved = json.loads(json.dumps(spec))
        moved["registers"][2]["bits"]["CTRL_START"] = 3
        self.assertNotEqual(hardware, schema.contract_id(moved))
        self.assertEqual(profile, recipe.profile_id(document))
        self.assertNotEqual(combined, recipe.combined_id(moved, document))

        edited = json.loads(json.dumps(document))
        for step in edited["templates"]["submit"]["steps"]:
            if step["action"] == "wait_irq":
                step["timeout_ms"] = 9
        self.assertEqual(hardware, schema.contract_id(spec))
        self.assertNotEqual(profile, recipe.profile_id(edited))
        self.assertNotEqual(combined, recipe.combined_id(spec, edited))

        renamed = json.loads(json.dumps(document))
        renamed["device_node"] = "/dev/vnpu9"
        legacy_spec = json.loads(json.dumps(spec))
        legacy_spec["device_node"] = "/dev/ignored"
        self.assertEqual(hardware, schema.contract_id(legacy_spec))
        self.assertNotEqual(profile, recipe.profile_id(renamed))
        self.assertNotEqual(combined, recipe.combined_id(spec, renamed))
        self.assertEqual(hardware, schema.contract_id(spec))

    def test_cross_validation_reports_symbol_and_advertise_errors(self):
        spec = schema.normalize(_legacy_v2_spec())
        unknown_reg = _minimal_recipe()
        unknown_reg["operations"][0]["steps"][0]["register"] = "NO_SUCH"
        ro_write = _minimal_recipe()
        ro_write["operations"][0]["steps"][0]["register"] = "REG_STATUS"
        wrong_bit = _minimal_recipe()
        wrong_bit["operations"][0]["steps"].insert(
            1,
            {"action": "set_bits", "register": "REG_CTRL", "bits": ["STAT_DONE"]},
        )
        missing_op = _minimal_recipe()
        missing_op["operations"][0]["hw_op"] = "OP_MISSING"
        missing_op["operations"][0]["steps"][0]["hw_op"] = "OP_MISSING"
        null_kernel = _minimal_recipe()
        null_kernel["operations"][0]["logical_op"] = "RELU"
        null_kernel["operations"][0]["hw_op"] = "OP_RELU"
        null_kernel["operations"][0]["steps"][0]["hw_op"] = "OP_RELU"
        bad_kernel = _minimal_recipe()
        bad_kernel["operations"][0]["logical_op"] = "INT8_DOT"
        bad_kernel["operations"][0]["hw_op"] = "OP_NOP"
        bad_kernel["operations"][0]["steps"][0]["hw_op"] = "OP_NOP"
        duplicate = _minimal_recipe()
        duplicate["operations"].append(json.loads(json.dumps(duplicate["operations"][0])))
        duplicate["operations"][1]["logical_op"] = "NOP"

        cases = {
            "unknown register": (unknown_reg, "unknown register"),
            "RO write": (ro_write, "requires RW"),
            "bit ownership": (wrong_bit, "is not a bit of REG_CTRL"),
            "missing hw op": (missing_op, "unknown hardware operation"),
            "null kernel": (null_kernel, "cannot be advertised"),
            "kernel compatibility": (bad_kernel, "incompatible"),
            "duplicate logical": (duplicate, "duplicates"),
        }
        for label, (document, needle) in cases.items():
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(needle in error for error in errors), (label, errors))

    def test_schema_rejects_control_flow_numbers_and_unknown_fields(self):
        spec = schema.load_and_validate(SPEC)
        jump = _minimal_recipe()
        jump["operations"][0]["steps"].insert(0, {"action": "goto", "target": "end"})
        embedded = _minimal_recipe()
        embedded["operations"][0]["steps"][0]["source"] = "*(volatile int *)0 = 1;"
        numeric = _minimal_recipe()
        numeric["operations"][0]["steps"][0]["offset"] = 16
        numeric["operations"][0]["steps"][0]["opcode"] = "0x01"
        loop = _minimal_recipe()
        loop["operations"][0]["steps"].insert(
            0, {"action": "loop", "count": 4, "body": []}
        )
        unsafe = _minimal_recipe()
        unsafe["profile_name"] = "bad-name"
        unsafe["operations"][0]["steps"][0]["register"] = "REG BAD"
        version = _minimal_recipe()
        version["schema_version"] = "9.9"
        for document, needle in (
            (jump, "unknown action 'goto'"),
            (embedded, "source: unknown field"),
            (numeric, "offset: unknown field"),
            (loop, "unknown action 'loop'"),
            (unsafe, "not an ASCII C identifier"),
            (version, "schema_version"),
        ):
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))
        self.assertTrue(
            any("opcode: unknown field" in error for error in _recipe_errors(spec, numeric)),
            _recipe_errors(spec, numeric),
        )

    def test_every_action_has_a_compiler_path_and_a_negative_check(self):
        spec = schema.normalize(_legacy_v2_spec())
        document = {
            "schema_version": recipe.SCHEMA_VERSION,
            "profile_name": "all_actions",
            "device_node": "/dev/vnpu0",
            "templates": {},
            "lifecycle": {
                "probe": [
                    {
                        "action": "read_expect",
                        "register": "REG_DEV_ID",
                        "mask": "0xFFFFFFFF",
                        "expected": "default",
                    },
                    {"action": "end"},
                ],
                "init": [
                    {"action": "write_imm", "register": "REG_VEC_LEN", "value": 0},
                    {"action": "clear_bits", "register": "REG_CTRL", "bits": ["CTRL_IRQ_EN"]},
                    {"action": "end"},
                ],
                "reset": [],
                "shutdown": [
                    {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_RESET"]},
                    {"action": "end"},
                ],
            },
            "operations": [
                {
                    "logical_op": "INT8_DOT",
                    "hw_op": "OP_INT8_DOT_PRODUCT",
                    "steps": [
                        {"action": "write_arg", "register": "REG_SRC_A_OFF", "arg": "src_a"},
                        {"action": "write_imm", "register": "REG_VEC_LEN", "value": "0x20"},
                        {
                            "action": "write_hw_op",
                            "register": "REG_OP_TYPE",
                            "hw_op": "OP_INT8_DOT_PRODUCT",
                        },
                        {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_START"]},
                        {
                            "action": "poll_any",
                            "register": "REG_STATUS",
                            "bits": ["STAT_ERR", "STAT_DONE"],
                            "max_iterations": 3,
                        },
                        {
                            "action": "poll_all",
                            "register": "REG_STATUS",
                            "bits": ["STAT_DONE", "STAT_ERR"],
                            "max_iterations": 5,
                        },
                        {"action": "read_result", "register": "REG_STATUS", "result": "status"},
                        {
                            "action": "read_result",
                            "register": "REG_EXEC_CYCLES",
                            "result": "cycles",
                        },
                        {"action": "end"},
                    ],
                }
            ],
        }
        compiled = recipe.compile_backend(spec, document)
        by_op = {}
        for step in compiled["operations"][0]["steps"]:
            by_op.setdefault(step["op"], step)
        self.assertEqual(by_op["write_arg"]["reg_offset"], 0x14)
        self.assertEqual(by_op["write_arg"]["aux"], "src_a")
        self.assertEqual(by_op["write_imm"]["imm_or_opcode"], 0x20)
        self.assertEqual(by_op["write_hw_op"]["imm_or_opcode"], 0x01)
        self.assertEqual(by_op["set_bits"]["bit_mask"], 0x01)
        self.assertEqual(by_op["poll_any"]["bit_mask"], 0x06)
        self.assertEqual(by_op["poll_any"]["max_iterations"], 3)
        self.assertEqual(by_op["poll_all"]["max_iterations"], 5)
        self.assertEqual(by_op["read_result"]["aux"], "status")
        self.assertEqual(by_op["read_result"]["bit_mask"], 0x02)
        self.assertEqual(by_op["read_result"]["imm_or_opcode"], 0x04)
        self.assertEqual(compiled["init"][1]["op"], "clear_bits")
        self.assertEqual(compiled["init"][1]["bit_mask"], 0x04)
        self.assertEqual(compiled["probe"][0]["op"], "read_expect")
        self.assertEqual(compiled["probe"][0]["imm_or_opcode"], 0x20260820)
        self.assertEqual(compiled["probe"][0]["bit_mask"], 0xFFFFFFFF)
        self.assertEqual(compiled["shutdown"][0]["bit_mask"], 0x02)
        header, source = gen_vchip.render_backend("all_actions", compiled)
        rendered = header + source
        for action, macro in gen_vchip.STEP_C.items():
            if action in recipe.V2_ACTIONS:
                continue
            self.assertIn(macro, rendered)
        self.assertNotIn("REG_", rendered)
        self.assertNotIn("resmgr_attach", rendered)

        negatives = []
        bad_arg = _minimal_recipe()
        bad_arg["operations"][0]["steps"].insert(
            0, {"action": "write_arg", "register": "REG_SRC_A_OFF", "arg": "opcode"}
        )
        negatives.append((bad_arg, "not a stable API argument"))
        bad_imm = _minimal_recipe()
        bad_imm["operations"][0]["steps"].insert(
            0, {"action": "write_imm", "register": "REG_VEC_LEN", "value": -1}
        )
        negatives.append((bad_imm, ".value:"))
        bad_clear = _minimal_recipe()
        bad_clear["operations"][0]["steps"].insert(
            0, {"action": "clear_bits", "register": "REG_CTRL", "bits": ["STAT_BUSY"]}
        )
        negatives.append((bad_clear, "is not a bit of REG_CTRL"))
        bad_poll = _minimal_recipe()
        bad_poll["operations"][0]["steps"].insert(
            0,
            {
                "action": "poll_any",
                "register": "REG_STATUS",
                "bits": ["STAT_DONE"],
                "max_iterations": 0,
            },
        )
        negatives.append((bad_poll, "non-zero"))
        bad_all = _minimal_recipe()
        bad_all["operations"][0]["steps"].insert(
            0,
            {"action": "poll_all", "register": "REG_STATUS", "bits": ["STAT_DONE"]},
        )
        negatives.append((bad_all, "max_iterations: required"))
        bad_result = _minimal_recipe()
        bad_result["operations"][0]["steps"].insert(
            0, {"action": "read_result", "register": "REG_STATUS", "result": "src_a"}
        )
        negatives.append((bad_result, "not a stable API result"))
        lifecycle_arg = _minimal_recipe()
        lifecycle_arg["lifecycle"]["init"] = [
            {"action": "write_arg", "register": "REG_SRC_A_OFF", "arg": "src_a"},
            {"action": "end"},
        ]
        negatives.append((lifecycle_arg, "not valid in a lifecycle recipe"))
        not_last = _minimal_recipe()
        not_last["operations"][0]["steps"] = [
            {"action": "end"},
            {
                "action": "write_hw_op",
                "register": "REG_OP_TYPE",
                "hw_op": "OP_NOP",
            },
        ]
        negatives.append((not_last, "end must be the final step"))
        for document, needle in negatives:
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))

        both = _minimal_recipe()
        both["operations"][0]["steps"][0]["register"] = "NO_SUCH"
        both["operations"][0]["steps"].insert(
            0,
            {
                "action": "poll_all",
                "register": "REG_STATUS",
                "bits": ["STAT_DONE"],
                "max_iterations": 0,
            },
        )
        errors = _recipe_errors(spec, both)
        self.assertTrue(any("unknown register" in error for error in errors), errors)
        self.assertTrue(any("non-zero" in error for error in errors), errors)

    def test_device_node_is_recipe_policy_and_hardware_id_ignores_it(self):
        spec = schema.load_and_validate(SPEC)
        self.assertNotIn("device_node", spec)
        hardware = schema.contract_id(spec)
        legacy = json.loads(json.dumps(spec))
        legacy["device_node"] = "/dev/vnpu0"
        self.assertEqual(schema.validate(schema.normalize(legacy)), [])
        self.assertEqual(hardware, schema.contract_id(legacy))
        unsafe_spec = json.loads(json.dumps(spec))
        unsafe_spec["device_node"] = "/dev/.."
        spec_errors = schema.validate(schema.normalize(unsafe_spec))
        self.assertTrue(any("device_node" in error for error in spec_errors), spec_errors)

        missing = _minimal_recipe()
        missing.pop("device_node")
        quoted = _minimal_recipe()
        quoted["device_node"] = '/dev/vnpu0"; system("bad")'
        dots = _minimal_recipe()
        dots["device_node"] = "/dev/.."
        for document in (missing, quoted, dots):
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(error.startswith("device_node:") for error in errors), errors)

    def test_operation_recipe_opcode_and_result_roles(self):
        spec = schema.normalize(_legacy_v2_spec())
        none = _minimal_recipe()
        none["operations"][0]["steps"] = [{"action": "end"}]
        twice = _minimal_recipe()
        twice["operations"][0]["steps"].insert(
            0,
            {
                "action": "write_hw_op",
                "register": "REG_OP_TYPE",
                "hw_op": "OP_NOP",
            },
        )
        wrong_opcode = _minimal_recipe()
        wrong_opcode["operations"][0]["steps"][0]["register"] = "REG_VEC_LEN"
        wrong_status = _minimal_recipe()
        wrong_status["operations"][0]["steps"].insert(
            1,
            {
                "action": "read_result",
                "register": "REG_EXEC_CYCLES",
                "result": "status",
            },
        )
        wrong_cycles = _minimal_recipe()
        wrong_cycles["operations"][0]["steps"].insert(
            1,
            {"action": "read_result", "register": "REG_STATUS", "result": "cycles"},
        )
        cases = (
            (none, "exactly one write_hw_op"),
            (twice, "found 2"),
            (wrong_opcode, "requires role 'opcode'"),
            (wrong_status, "requires role 'status'"),
            (wrong_cycles, "requires role 'cycles'"),
        )
        for document, needle in cases:
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))
        # write_arg / write_imm stay free to name any legal RW register.
        free = _minimal_recipe()
        free["operations"][0]["steps"].insert(
            0, {"action": "write_imm", "register": "REG_SRC_A_OFF", "value": 7}
        )
        self.assertEqual(_recipe_errors(spec, free), [])

    def test_templates_probe_and_profile_identity(self):
        spec = schema.normalize(_legacy_v2_spec())
        inline = _minimal_recipe()
        shared = json.loads(json.dumps(inline["operations"][0]["steps"]))
        for step in shared:
            if step["action"] == "write_hw_op":
                step.pop("hw_op")
        templated = _minimal_recipe()
        templated["templates"] = {"doorbell": {"steps": shared}}
        templated["operations"][0].pop("steps")
        templated["operations"][0]["template"] = "doorbell"
        explicit = json.loads(json.dumps(templated))
        explicit["templates"]["doorbell"]["steps"][0]["hw_op"] = "$hw_op"
        reordered = json.loads(json.dumps(templated))
        reordered["templates"] = {
            "extra": {"steps": shared},
            "doorbell": reordered["templates"]["doorbell"],
        }
        reordered["operations"].append({
            "logical_op": "INT8_DOT",
            "hw_op": "OP_INT8_DOT_PRODUCT",
            "template": "doorbell",
        })
        swapped = json.loads(json.dumps(reordered))
        swapped["templates"] = {
            key: swapped["templates"][key] for key in reversed(list(swapped["templates"]))
        }
        swapped["description"] = "order and prose do not count"
        self.assertEqual(_recipe_errors(spec, templated), [])
        self.assertEqual(
            recipe.compile_backend(spec, inline)["operations"],
            recipe.compile_backend(spec, templated)["operations"],
        )
        self.assertNotEqual(recipe.profile_id(inline), recipe.profile_id(templated))
        self.assertEqual(recipe.profile_id(templated), recipe.profile_id(explicit))
        self.assertEqual(recipe.profile_id(reordered), recipe.profile_id(swapped))
        changed = json.loads(json.dumps(templated))
        changed["templates"]["doorbell"]["steps"][0]["register"] = "REG_VEC_LEN"
        self.assertNotEqual(recipe.profile_id(templated), recipe.profile_id(changed))

        unknown = json.loads(json.dumps(templated))
        unknown["operations"][0]["template"] = "missing"
        nested = _minimal_recipe()
        nested["templates"] = {"doorbell": {"template": "doorbell", "steps": shared}}
        step_nested = json.loads(json.dumps(templated))
        step_nested["templates"]["doorbell"]["steps"][0]["template"] = "doorbell"
        action_nested = json.loads(json.dumps(templated))
        action_nested["templates"]["doorbell"]["steps"].insert(
            0, {"action": "template", "name": "doorbell"}
        )
        placeholder = json.loads(json.dumps(templated))
        placeholder["templates"]["doorbell"]["steps"][1]["register"] = "$src"
        inline_placeholder = _minimal_recipe()
        inline_placeholder["operations"][0]["steps"][0]["hw_op"] = "$hw_op"
        conflict = json.loads(json.dumps(templated))
        conflict["operations"][0]["steps"] = shared
        overridden = json.loads(json.dumps(templated))
        overridden["operations"][0]["overrides"] = {"hw_op": "OP_NOP"}
        mismatched = json.loads(json.dumps(templated))
        mismatched["templates"]["doorbell"]["steps"][0]["hw_op"] = "OP_NOP"
        mismatched["operations"][0]["hw_op"] = "OP_INT8_DOT_PRODUCT"
        mismatched["operations"][0]["logical_op"] = "INT8_DOT"
        old = _minimal_recipe()
        old["schema_version"] = "1.0"
        missing_probe = _minimal_recipe()
        missing_probe["lifecycle"].pop("probe")
        bad_mask = _minimal_recipe()
        bad_mask["lifecycle"]["probe"] = [
            {
                "action": "read_expect",
                "register": "REG_DEV_ID",
                "mask": 0,
                "expected": "default",
            },
            {"action": "end"},
        ]
        outside = _minimal_recipe()
        outside["lifecycle"]["probe"] = [
            {
                "action": "read_expect",
                "register": "REG_DEV_ID",
                "mask": 1,
                "expected": 2,
            },
            {"action": "end"},
        ]
        bad_token = _minimal_recipe()
        bad_token["lifecycle"]["probe"] = [
            {
                "action": "read_expect",
                "register": "REG_DEV_ID",
                "mask": "0xFFFFFFFF",
                "expected": "$default",
            },
            {"action": "end"},
        ]
        cases = (
            (unknown, "unknown template"),
            (nested, "template nesting is not allowed"),
            (step_nested, "template nesting is not allowed"),
            (action_nested, "template nesting is not allowed"),
            (placeholder, "unknown placeholder"),
            (inline_placeholder, "unknown placeholder"),
            (conflict, "inline steps and template conflict"),
            (overridden, "illegal override"),
            (mismatched, "illegal override"),
            (old, "schema_version"),
            (missing_probe, "lifecycle.probe"),
            (bad_mask, "must be non-zero"),
            (outside, "bits outside mask"),
            (bad_token, "unknown placeholder"),
        )
        for document, needle in cases:
            errors = _recipe_errors(spec, document)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))


class TestLibVnpu(unittest.TestCase):
    def test_public_client_does_not_see_devctl_or_chip_details(self):
        client = (ROOT / "tests" / "qnx" / "vnpu_client.c").read_text(encoding="utf-8")
        header = (ROOT / "qnx" / "lib" / "libvnpu.h").read_text(encoding="utf-8")
        api = (ROOT / "qnx" / "driver" / "vnpu_api.h").read_text(encoding="utf-8")
        makefile = (ROOT / "qnx" / "driver" / "Makefile").read_text(encoding="utf-8")
        for banned in (
            "devctl(",
            "#include <devctl.h>",
            "DCMD_",
            "vnpu_api.h",
            "REG_",
            "0x8020",
            "0x8030",
        ):
            self.assertNotIn(banned, client, banned)
        self.assertIn("libvnpu.h", client)
        self.assertIn("vnpu_submit", client)
        for banned in ("devctl.h", "DCMD_", "0x8020", "0x8030", "REG_OP", "tiny_mlp", "h20_lite"):
            self.assertNotIn(banned, header, banned)
        self.assertNotIn("devctl.h", api)
        self.assertNotIn("DCMD_", api)
        self.assertIn("libvnpu.a", makefile)
        self.assertIn("$(LIBVNPU_A)", makefile)
        self.assertIn("ntox86_64-ar", makefile)

    def test_host_lib_checks(self):
        with tempfile.TemporaryDirectory(prefix="libvnpu-") as binary_dir:
            binary = Path(binary_dir) / "test_libvnpu"
            proc = subprocess.run(
                [
                    "gcc",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-DVNPU_HOST_TEST",
                    "-I",
                    str(ROOT / "qnx" / "driver"),
                    "-I",
                    str(ROOT / "qnx" / "lib"),
                    "-o",
                    str(binary),
                    str(ROOT / "tests" / "host" / "test_libvnpu.c"),
                    str(ROOT / "qnx" / "lib" / "libvnpu.c"),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = subprocess.run(
                [str(binary)], capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("libvnpu host checks passed", proc.stdout)
        self.assertFalse(Path(binary_dir).exists())

    def test_engine_normalizes_status_on_the_host(self):
        with tempfile.TemporaryDirectory(prefix="vnpu-engine-") as binary_dir:
            binary = Path(binary_dir) / "test_engine_status"
            proc = subprocess.run(
                [
                    "gcc",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-DEOK=0",
                    "-I",
                    str(ROOT / "qnx" / "driver"),
                    "-I",
                    str(ROOT / "qnx" / "driver" / "core"),
                    "-o",
                    str(binary),
                    str(ROOT / "tests" / "host" / "test_engine_status.c"),
                    str(ROOT / "qnx" / "driver" / "core" / "vnpu_engine.c"),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = subprocess.run(
                [str(binary)], capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("engine status checks passed", proc.stdout)
        self.assertFalse(Path(binary_dir).exists())

    def test_legacy_bitfields_must_match_register_bits(self):
        partial = _legacy_v2_spec()
        del partial["bitfields"]["STAT_ERR"]
        partial_errors = _errors(partial)
        self.assertTrue(
            any("partial" in error and "STAT_ERR" in error for error in partial_errors),
            partial_errors,
        )

        unknown = _legacy_v2_spec()
        unknown["bitfields"]["NOT_A_BIT"] = "0x08"
        unknown_errors = _errors(unknown)
        self.assertTrue(
            any("unknown bit" in error and "NOT_A_BIT" in error for error in unknown_errors),
            unknown_errors,
        )

        mismatch = _legacy_v2_spec()
        mismatch["bitfields"]["STAT_DONE"] = "0x80"
        mismatch_errors = _errors(mismatch)
        self.assertTrue(
            any("mismatch" in error and "STAT_DONE" in error for error in mismatch_errors),
            mismatch_errors,
        )

        legacy = _legacy_v2_spec()
        for reg in legacy["registers"]:
            reg.pop("bits", None)
        self.assertEqual(_errors(legacy), [])

    def test_contract_id_covers_bit_semantics_that_affect_generation(self):
        spec = schema.normalize(_legacy_v2_spec())
        original = schema.contract_id(spec)
        header = gen_vchip.generate_header(spec)

        spelling = json.loads(json.dumps(spec))
        spelling["bitfields"]["CTRL_START"] = "0x1"
        self.assertEqual(schema.validate(schema.normalize(spelling)), [])
        self.assertEqual(schema.contract_id(spelling), original)
        self.assertEqual(gen_vchip.generate_header(spelling), header)
        self.assertIn("#define VNPU_H20_LITE_CTRL_START_BITMASK  0x01", header)

        divergent = json.loads(json.dumps(spec))
        divergent["bitfields"]["STAT_DONE"] = "0x80"
        self.assertTrue(schema.validate(schema.normalize(divergent)))

        for role, bit, new_pos in (
            ("ctrl", "CTRL_START", 5),
            ("ctrl", "CTRL_RESET", 6),
            ("ctrl", "CTRL_IRQ_EN", 7),
            ("status", "STAT_BUSY", 9),
            ("status", "STAT_DONE", 10),
            ("status", "STAT_ERR", 11),
        ):
            moved = json.loads(json.dumps(spec))
            reg = next(item for item in moved["registers"] if item["role"] == role)
            reg["bits"][bit] = new_pos
            moved["bitfields"][bit] = schema.bitmask_hex(new_pos)
            self.assertEqual(schema.validate(schema.normalize(moved)), [], bit)
            self.assertNotEqual(schema.contract_id(moved), original, bit)
            moved_header = gen_vchip.generate_header(moved)
            self.assertNotEqual(moved_header, header, bit)
            self.assertIn(schema.bitmask_hex(new_pos), moved_header)

        dropped = json.loads(json.dumps(spec))
        ctrl = next(item for item in dropped["registers"] if item["role"] == "ctrl")
        del ctrl["bits"]["CTRL_IRQ_EN"]
        del dropped["bitfields"]["CTRL_IRQ_EN"]
        self.assertEqual(schema.validate(schema.normalize(dropped)), [])
        self.assertNotEqual(schema.contract_id(dropped), original)
        dropped_header = gen_vchip.generate_header(dropped)
        self.assertNotIn("CTRL_IRQ_EN", dropped_header)

    def test_pure_nop_shell_compiles_without_unused_locals(self):
        spec = _legacy_v2_spec()
        spec["qemu_device_name"] = "vnpu-nop"
        spec["compute_arch"]["supported_ops"] = [
            {"name": "OP_NOP", "code": "0x00", "kernel": "nop"}
        ]
        recipe_doc = _minimal_recipe()
        produced = [
            ROOT / "qnx" / "driver" / "generated" / "nop_only_backend.h",
            ROOT / "qnx" / "driver" / "generated" / "nop_only_backend.c",
            ROOT / "qnx" / "driver" / "generated" / "nop_only_devctl.h",
        ]
        with tempfile.TemporaryDirectory() as directory:
            chip = Path(directory) / "nop_only"
            chip.mkdir()
            (chip / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
            (chip / "recipe.json").write_text(json.dumps(recipe_doc), encoding="utf-8")
            qemu_c = chip / "vnpu_nop.c"
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(GEN),
                        "validate",
                        "--spec",
                        str(chip / "spec.json"),
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(GEN),
                        "generate",
                        "--spec",
                        str(chip / "spec.json"),
                        "--qemu-c-out",
                        str(qemu_c),
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
                text = qemu_c.read_text(encoding="utf-8")
                for banned in (
                    "ranges_overlap",
                    "range_oob",
                    "vnpu_nop_execute",
                    "VNPU_H20_LITE_OP_NOP",
                ):
                    self.assertNotIn(banned, text, banned)
                stubs = chip / "stubs"
                _write_qemu_stub_headers(stubs)
                compiled = subprocess.run(
                    [
                        "gcc",
                        "-std=c11",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-Wunused-variable",
                        "-Wunused-function",
                        "-Wmissing-prototypes",
                        "-Wstrict-prototypes",
                        "-c",
                        str(qemu_c),
                        "-I",
                        str(chip),
                        "-I",
                        str(stubs),
                        "-o",
                        str(chip / "vnpu_nop.o"),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
            finally:
                for path in produced:
                    path.unlink(missing_ok=True)

    def test_boot_reader_deadline_kills_and_keeps_log(self):
        qnx_tests = ROOT / "tests" / "qnx"
        if str(qnx_tests) not in sys.path:
            sys.path.insert(0, str(qnx_tests))
        import test_l3

        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; print('hello-from-guest', flush=True); time.sleep(30)",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        started = time.monotonic()
        try:
            log, timed_out = test_l3.read_stdout_until(proc, 0.8, "L3 done")
        finally:
            test_l3._kill_proc(proc)
            if proc.stdout is not None:
                proc.stdout.close()
        self.assertTrue(timed_out)
        self.assertIn("hello-from-guest", log)
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertIsNotNone(proc.poll())

    def test_kvm_fallback_is_cpu_max(self):
        qnx_tests = ROOT / "tests" / "qnx"
        if str(qnx_tests) not in sys.path:
            sys.path.insert(0, str(qnx_tests))
        import test_l3

        self.assertNotIn("qemu64", test_l3.qemu_cpu_args())
        with unittest.mock.patch.object(test_l3.os.path, "exists", return_value=False):
            self.assertEqual(test_l3.qemu_cpu_args(), ["-cpu", "max"])
        with unittest.mock.patch.object(test_l3.os.path, "exists", return_value=True), \
                unittest.mock.patch.object(test_l3.os, "access", return_value=False):
            self.assertEqual(test_l3.qemu_cpu_args(), ["-cpu", "max"])
        with unittest.mock.patch.object(test_l3.os.path, "exists", return_value=True), \
                unittest.mock.patch.object(test_l3.os, "access", return_value=True):
            self.assertEqual(
                test_l3.qemu_cpu_args(), ["-enable-kvm", "-cpu", "host"]
            )


def _write_qemu_stub_headers(stub_root: Path) -> None:
    """Minimal C11 stubs of QEMU headers to compile/link generated shells standalone."""
    files = {
        "qemu/osdep.h": (
            "#ifndef STUB_QEMU_OSDEP_H\n"
            "#define STUB_QEMU_OSDEP_H\n"
            "#include <stdbool.h>\n"
            "#include <stddef.h>\n"
            "#include <stdint.h>\n"
            "#include <string.h>\n"
            "typedef uint64_t hwaddr;\n"
            "typedef struct Object { int unused; } Object;\n"
            "typedef struct ObjectClass { int unused; } ObjectClass;\n"
            "typedef struct DeviceState { Object parent_obj; } DeviceState;\n"
            "typedef struct Property { const char *name; } Property;\n"
            "typedef struct DeviceClass {\n"
            "    const char *desc;\n"
            "    unsigned long categories[1];\n"
            "    void (*reset)(DeviceState *dev);\n"
            "    const Property *props;\n"
            "} DeviceClass;\n"
            "typedef struct InterfaceInfo { const char *type; } InterfaceInfo;\n"
            "typedef struct TypeInfo {\n"
            "    const char *name;\n"
            "    const char *parent;\n"
            "    size_t instance_size;\n"
            "    void (*instance_init)(Object *obj);\n"
            "    void (*class_init)(ObjectClass *klass, void *data);\n"
            "    const InterfaceInfo *interfaces;\n"
            "} TypeInfo;\n"
            "#define OBJECT(x) ((Object *)(x))\n"
            "#define DEVICE_CLASS(x) ((DeviceClass *)(x))\n"
            "#define DEVICE_CATEGORY_MISC 0\n"
            "#define INTERFACE_CONVENTIONAL_PCI_DEVICE \"conventional-pci-device\"\n"
            "#define TYPE_PCI_DEVICE \"pci-device\"\n"
            "#define OBJECT_DECLARE_SIMPLE_TYPE(InstanceType, MODULE_OBJ_NAME) \\\n"
            "    typedef struct InstanceType InstanceType; \\\n"
            "    static inline InstanceType *MODULE_OBJ_NAME(const void *obj) \\\n"
            "    { return (InstanceType *)obj; }\n"
            "static inline void set_bit(int nr, unsigned long *addr) { *addr |= 1UL << nr; }\n"
            "static inline void device_class_set_props(DeviceClass *dc, const Property *p)\n"
            "{ dc->props = p; }\n"
            "extern const TypeInfo *stub_registered_type;\n"
            "static inline void type_register_static(const TypeInfo *info)\n"
            "{ stub_registered_type = info; }\n"
            "#endif\n"
        ),
        "qemu/log.h": "#ifndef STUB_QEMU_LOG_H\n#define STUB_QEMU_LOG_H\n#endif\n",
        "qemu/module.h": (
            "#ifndef STUB_QEMU_MODULE_H\n"
            "#define STUB_QEMU_MODULE_H\n"
            "#define type_init(fn) static void (*const stub_init_##fn)(void) = (fn); \\\n"
            "    void stub_run_type_init(void); void stub_run_type_init(void) { stub_init_##fn(); }\n"
            "#endif\n"
        ),
        "qemu/units.h": "#ifndef STUB_QEMU_UNITS_H\n#define STUB_QEMU_UNITS_H\n#endif\n",
        "qemu/timer.h": (
            "#ifndef STUB_QEMU_TIMER_H\n"
            "#define STUB_QEMU_TIMER_H\n"
            "#include <stdint.h>\n"
            "typedef enum { QEMU_CLOCK_VIRTUAL = 0 } QEMUClockType;\n"
            "typedef void (*QEMUTimerCB)(void *opaque);\n"
            "typedef struct QEMUTimer {\n"
            "    QEMUTimerCB cb;\n"
            "    void *opaque;\n"
            "    int64_t expire_ns;\n"
            "    bool armed;\n"
            "} QEMUTimer;\n"
            "extern int64_t stub_virtual_ns;\n"
            "static inline int64_t qemu_clock_get_ns(QEMUClockType type)\n"
            "{ (void)type; return stub_virtual_ns; }\n"
            "static inline void timer_init_ns(QEMUTimer *t, QEMUClockType type,\n"
            "                                 QEMUTimerCB cb, void *opaque)\n"
            "{ (void)type; t->cb = cb; t->opaque = opaque; t->armed = false; t->expire_ns = 0; }\n"
            "static inline void timer_mod_ns(QEMUTimer *t, int64_t expire)\n"
            "{ t->expire_ns = expire; t->armed = true; }\n"
            "static inline void timer_del(QEMUTimer *t) { t->armed = false; }\n"
            "#endif\n"
        ),
        "hw/pci/pci.h": (
            "#ifndef STUB_HW_PCI_H\n"
            "#define STUB_HW_PCI_H\n"
            "#include <stdint.h>\n"
            "#define PCI_BASE_ADDRESS_SPACE_MEMORY 0x0\n"
            "#define PCI_BASE_ADDRESS_MEM_TYPE_64  0x4\n"
            "#define PCI_BASE_ADDRESS_MEM_PREFETCH 0x8\n"
            "#define PCI_INTERRUPT_PIN             0x3d\n"
            "#define PCI_CLASS_PROCESSOR_CO        0x0b40\n"
            "#define DEVICE_LITTLE_ENDIAN          0\n"
            "typedef struct MemoryRegionOps {\n"
            "    uint64_t (*read)(void *opaque, hwaddr addr, unsigned size);\n"
            "    void (*write)(void *opaque, hwaddr addr, uint64_t val, unsigned size);\n"
            "    int endianness;\n"
            "    struct { unsigned min_access_size; unsigned max_access_size; bool unaligned; } valid;\n"
            "    struct { unsigned min_access_size; unsigned max_access_size; bool unaligned; } impl;\n"
            "} MemoryRegionOps;\n"
            "typedef struct MemoryRegion {\n"
            "    const MemoryRegionOps *ops;\n"
            "    void *opaque;\n"
            "    uint8_t *ram;\n"
            "    uint64_t size;\n"
            "} MemoryRegion;\n"
            "typedef struct Error Error;\n"
            "extern uint8_t *stub_bar2_ram;\n"
            "extern const MemoryRegionOps *stub_bar0_ops;\n"
            "extern void *stub_bar0_opaque;\n"
            "static inline void memory_region_init_io(MemoryRegion *mr, Object *owner,\n"
            "    const MemoryRegionOps *ops, void *opaque, const char *name, uint64_t size)\n"
            "{ (void)owner; (void)name; mr->ops = ops; mr->opaque = opaque; mr->size = size;\n"
            "  stub_bar0_ops = ops; stub_bar0_opaque = opaque; }\n"
            "static inline void memory_region_init_ram(MemoryRegion *mr, Object *owner,\n"
            "    const char *name, uint64_t size, Error **errp)\n"
            "{ (void)owner; (void)name; (void)errp; mr->ram = stub_bar2_ram; mr->size = size; }\n"
            "static inline void *memory_region_get_ram_ptr(MemoryRegion *mr) { return mr->ram; }\n"
            "#endif\n"
        ),
        "hw/pci/pci_device.h": (
            "#ifndef STUB_HW_PCI_DEVICE_H\n"
            "#define STUB_HW_PCI_DEVICE_H\n"
            "#include \"hw/pci/pci.h\"\n"
            "typedef struct PCIDevice {\n"
            "    DeviceState qdev;\n"
            "    uint8_t config[256];\n"
            "} PCIDevice;\n"
            "typedef struct PCIDeviceClass {\n"
            "    DeviceClass parent_class;\n"
            "    void (*realize)(PCIDevice *pci, Error **errp);\n"
            "    void (*exit)(PCIDevice *pci);\n"
            "    uint16_t vendor_id;\n"
            "    uint16_t device_id;\n"
            "    uint8_t revision;\n"
            "    uint16_t class_id;\n"
            "} PCIDeviceClass;\n"
            "#define PCI_DEVICE(x) ((PCIDevice *)(x))\n"
            "#define PCI_DEVICE_CLASS(x) ((PCIDeviceClass *)(x))\n"
            "static inline void pci_register_bar(PCIDevice *pci, int region_num,\n"
            "                                    uint8_t attr, MemoryRegion *mr)\n"
            "{ (void)pci; (void)region_num; (void)attr; (void)mr; }\n"
            "#endif\n"
        ),
        "hw/pci/msi.h": (
            "#ifndef STUB_HW_PCI_MSI_H\n"
            "#define STUB_HW_PCI_MSI_H\n"
            "#include \"hw/pci/pci_device.h\"\n"
            "extern int stub_msi_notifies;\n"
            "extern bool stub_msi_on;\n"
            "static inline int msi_init(PCIDevice *dev, uint8_t offset, unsigned int nr_vectors,\n"
            "                           bool msi64bit, bool msi_per_vector_mask, Error **errp)\n"
            "{ (void)dev; (void)offset; (void)nr_vectors; (void)msi64bit;\n"
            "  (void)msi_per_vector_mask; (void)errp; return 0; }\n"
            "static inline void msi_uninit(PCIDevice *dev) { (void)dev; }\n"
            "static inline bool msi_enabled(const PCIDevice *dev) { (void)dev; return stub_msi_on; }\n"
            "static inline void msi_notify(PCIDevice *dev, unsigned int vector)\n"
            "{ (void)dev; (void)vector; stub_msi_notifies++; }\n"
            "#endif\n"
        ),
        "hw/qdev-properties.h": (
            "#ifndef STUB_HW_QDEV_PROPERTIES_H\n"
            "#define STUB_HW_QDEV_PROPERTIES_H\n"
            "#define DEFINE_PROP_UINT64(name, state, field, defval) { (name) }\n"
            "#define DEFINE_PROP_END_OF_LIST() { NULL }\n"
            "#endif\n"
        ),
        "qapi/error.h": "#ifndef STUB_QAPI_ERROR_H\n#define STUB_QAPI_ERROR_H\n#endif\n",
    }
    for rel, content in files.items():
        path = stub_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


V3_FIXTURE = ROOT / "tests" / "generator" / "fixtures" / "h20_lite_v3"
V3_SPEC = V3_FIXTURE / "spec.json"
V3_RECIPE = V3_FIXTURE / "recipe.json"
BACKEND_H = ROOT / "qnx" / "driver" / "core" / "vnpu_backend.h"

# Shipped tiny_mlp 2.0 identities. recipe_profile_id stays frozen; hardware and
# combined IDs are those hashes only while OP_INT8_DOT_PRODUCT remains 0x10.
SHIPPED_TINY_MLP_DOT = 0x10
LEGACY_IDS = {
    "tiny_mlp": (
        "b0d9c627459996592e701474d68575ae2646acd182c671b31198811e55f18a31",
        "d55f421b4b2ea36e2ba36f80f774c2816ae586ea49fb7702ab407157d8a1ddeb",
        "1790a117d62de984604a409044f5728c1284076c7967975f56e4ff440fb6f5af",
    ),
}
STEP_ENUM_ABI = {
    "VNPU_STEP_WRITE_ARG": 1,
    "VNPU_STEP_WRITE_IMM": 2,
    "VNPU_STEP_WRITE_HW_OP": 3,
    "VNPU_STEP_SET_BITS": 4,
    "VNPU_STEP_CLEAR_BITS": 5,
    "VNPU_STEP_POLL_ANY": 6,
    "VNPU_STEP_POLL_ALL": 7,
    "VNPU_STEP_READ_RESULT": 8,
    "VNPU_STEP_END": 9,
    "VNPU_STEP_READ_EXPECT": 10,
    "VNPU_STEP_WRITE_DESCRIPTOR": 11,
    "VNPU_STEP_WAIT_IRQ": 12,
}


def _v3_spec() -> dict:
    return json.loads(V3_SPEC.read_text(encoding="utf-8"))


def _v3_recipe() -> dict:
    return json.loads(V3_RECIPE.read_text(encoding="utf-8"))


def _copy(value):
    return json.loads(json.dumps(value))


def _reg(spec: dict, role: str) -> dict:
    return next(reg for reg in spec["registers"] if reg.get("role") == role)


def _v3_inline_recipe(steps: list) -> dict:
    document = _v3_recipe()
    document["templates"] = {}
    document["operations"] = [
        {"logical_op": "NOP", "hw_op": "OP_NOP", "steps": steps}
    ]
    return document


def _v3_submit_steps() -> list:
    return [
        {"action": "write_descriptor", "register": "REG_DESC_OFF", "hw_op": "OP_NOP"},
        {"action": "set_bits", "register": "REG_CTRL", "bits": ["CTRL_START"]},
        {
            "action": "wait_irq",
            "register": "REG_IRQ_STATUS",
            "bits": ["IRQ_DONE", "IRQ_ERR"],
            "timeout_ms": 1000,
        },
        {"action": "read_result", "register": "REG_STATUS", "result": "status"},
        {"action": "end"},
    ]


def _as_mmio_poll_v3(spec: dict) -> dict:
    """The shipped 2.0 h20 contract restated explicitly as schema 3.0."""
    v3 = _copy(spec)
    v3["schema_version"] = "3.0"
    v3["submission"] = {"mode": "mmio_registers"}
    v3["completion"] = {"mode": "poll"}
    return v3


class TestSpecV3Contract(unittest.TestCase):
    def test_legacy_ids_steps_and_backends_are_frozen(self):
        for stem, (hardware, profile, combined) in LEGACY_IDS.items():
            spec_path = ROOT / "chips" / stem / "spec.json"
            spec = schema.load_and_validate(spec_path)
            document = json.loads(
                (spec_path.parent / "recipe.json").read_text(encoding="utf-8")
            )
            self.assertEqual(spec["schema_version"], "2.0", stem)
            self.assertEqual(document["schema_version"], "1.1", stem)
            live_hardware = schema.contract_id(spec)
            live_profile = recipe.profile_id(document)
            live_combined = recipe.combined_id(spec, document)
            self.assertEqual(live_profile, profile, stem)
            if stem == "tiny_mlp" and _op_code(spec, "OP_INT8_DOT_PRODUCT") != SHIPPED_TINY_MLP_DOT:
                self.assertNotEqual(live_hardware, hardware, stem)
                self.assertNotEqual(live_combined, combined, stem)
            else:
                self.assertEqual(live_hardware, hardware, stem)
                self.assertEqual(live_combined, combined, stem)
            self.assertNotIn("submission", schema.semantic_contract(spec))
            compiled = recipe.compile_backend(spec, document)
            self.assertEqual(compiled["submission"], "mmio_registers")
            self.assertEqual(compiled["completion"], "poll")
            self.assertIsNone(compiled["descriptor"])
            self.assertIsNone(compiled["irq"])
            self.assertEqual(compiled["bar2_reserved"], {"offset": 0, "size": 0})
            _, source = gen_vchip.render_backend(stem, compiled)
            shipped = (
                ROOT / "qnx" / "driver" / "generated" / f"{stem}_backend.c"
            ).read_text(encoding="utf-8")
            self.assertEqual(source, shipped, stem)
            for field in (".submission", ".descriptor", ".completion", ".irq"):
                self.assertNotIn(field, source, stem)

    def test_step_enum_is_append_only(self):
        header = BACKEND_H.read_text(encoding="utf-8")
        body = header.split("typedef enum {", 1)[1].split("} vnpu_step_op_t;", 1)[0]
        found = {
            name: int(value)
            for name, value in re.findall(r"(VNPU_STEP_[A-Z_]+)\s*=\s*(\d+)", body)
        }
        self.assertEqual(found, STEP_ENUM_ABI)
        self.assertEqual(set(gen_vchip.STEP_C), set(recipe.ACTIONS))
        self.assertEqual(set(gen_vchip.STEP_C.values()), set(STEP_ENUM_ABI))
        self.assertEqual(recipe.ACTIONS[-2:], ("write_descriptor", "wait_irq"))
        tail = header.split("const vnpu_op_recipe_t *ops;", 1)[1]
        self.assertLess(tail.index("op_count"), tail.index("submission"))

    def test_descriptor_layout_matches_c_abi_and_encoder(self):
        header = BACKEND_H.read_text(encoding="utf-8")
        defines = {
            name: int(value)
            for name, value in re.findall(r"#define (VNPU_\w+)\s+(\d+)u", header)
        }
        self.assertEqual(defines["VNPU_DESC_SIZE"], 32)
        self.assertEqual(schema.DESCRIPTOR_SIZE, 32)
        self.assertEqual(defines["VNPU_BAR2_RESERVED_SIZE"], schema.BAR2_RESERVED_BYTES)
        end = 0
        for name, offset, width in schema.DESCRIPTOR_LAYOUT:
            self.assertEqual(defines[f"VNPU_DESC_OFF_{name.upper()}"], offset, name)
            self.assertEqual(offset, end, name)
            end = offset + width
        self.assertEqual(end, 32)
        raw = schema.pack_descriptor(
            0x56444553, 1, 0x01, 0x100, 0x200, 0x300, 16, flags=0x80000001
        )
        self.assertEqual(len(raw), 32)
        self.assertEqual(raw[0:4], (0x56444553).to_bytes(4, "little"))
        self.assertEqual(raw[4:6], (1).to_bytes(2, "little"))
        self.assertEqual(raw[6:8], (32).to_bytes(2, "little"))
        self.assertEqual(raw[28:32], (0x80000001).to_bytes(4, "little"))
        self.assertEqual(
            schema.unpack_descriptor(raw),
            {
                "magic": 0x56444553, "version": 1, "size": 32, "opcode": 1,
                "src_a": 0x100, "src_b": 0x200, "dst": 0x300, "len": 16,
                "flags": 0x80000001,
            },
        )

    def test_h20_v3_fixture_validates_and_compiles(self):
        spec = schema.load_and_validate(V3_SPEC)
        document = _v3_recipe()
        self.assertEqual(_recipe_errors(spec, document), [])
        compiled = recipe.compile_backend(spec, document)
        bar2 = 64 * 1024 * 1024
        self.assertEqual(compiled["submission"], "bar2_descriptor")
        self.assertEqual(compiled["completion"], "msi")
        self.assertEqual(
            compiled["descriptor"],
            {
                "magic": 0x56444553, "version": 1, "size": 32,
                "bar2_offset": bar2 - 4096, "offset_reg": 0x28, "length_reg": 0x30,
            },
        )
        self.assertEqual(compiled["bar0_min"], 0x34)
        tiny_doc = json.loads((TINY.parent / "recipe.json").read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(op["logical_op"] for op in compiled["operations"]),
            sorted(op["logical_op"] for op in tiny_doc["operations"]),
        )
        self.assertEqual(
            sorted(op["logical_op"] for op in compiled["operations"]),
            sorted(schema.LOGICAL_OPS),
        )
        self.assertEqual(
            {op["logical_op"]: op["hw_opcode"] for op in compiled["operations"]},
            {"NOP": 0x00, "INT8_DOT": 0x01, "RELU": 0x02, "MATMUL_4X4": 0x03},
        )
        kernels = {
            op["name"]: op["kernel"] for op in spec["compute_arch"]["supported_ops"]
        }
        self.assertEqual(kernels["OP_RELU"], "int8_relu")
        self.assertEqual(kernels["OP_MATMUL_4X4"], "int8_matmul_4x4")
        for operation in compiled["operations"]:
            write = operation["steps"][0]
            self.assertEqual(write["op"], "write_descriptor")
            self.assertEqual(write["reg_offset"], compiled["descriptor"]["offset_reg"])
            self.assertEqual(write["imm_or_opcode"], operation["hw_opcode"])
        self.assertEqual(compiled["bar2_reserved"], {"offset": bar2 - 4096, "size": 4096})
        self.assertEqual(
            compiled["irq"],
            {"vector_count": 1, "status_offset": 0x2C, "done_mask": 0x1, "err_mask": 0x2},
        )
        dot = next(op for op in compiled["operations"] if op["logical_op"] == "INT8_DOT")
        self.assertEqual(
            [step["op"] for step in dot["steps"]],
            ["write_descriptor", "set_bits", "wait_irq", "read_result", "read_result", "end"],
        )
        write, _, wait = dot["steps"][:3]
        self.assertEqual(
            (write["reg_offset"], write["imm_or_opcode"], write["bit_mask"]), (0x28, 0x01, 0)
        )
        self.assertEqual(
            (wait["reg_offset"], wait["bit_mask"], wait["max_iterations"]), (0x2C, 0x3, 1000)
        )
        self.assertEqual(compiled["init"][0]["op"], "write_imm")
        self.assertEqual(compiled["init"][0]["reg_offset"], 0x2C)

        header, source = gen_vchip.render_backend("h20_lite_v3", compiled)
        self.assertIn("{ VNPU_STEP_WRITE_DESCRIPTOR, 0, 0x28u, 0x1u, 0x0u, 0u },", source)
        self.assertIn("{ VNPU_STEP_WAIT_IRQ, 0, 0x2cu, 0x0u, 0x3u, 1000u },", source)
        self.assertIn(".submission = VNPU_SUBMISSION_BAR2_DESCRIPTOR", source)
        self.assertIn(".completion = VNPU_COMPLETION_MSI", source)
        self.assertIn(".bar2_reserved_offset = 0x3fff000u", source)
        self.assertIn(".bar2_reserved_size = 0x1000u", source)
        self.assertIn(
            ".bar2_offset = 0x3fff000u, .offset_reg = 0x28u, .length_reg = 0x30u }",
            source,
        )
        self.assertIn("h20_lite_v3_relu_steps", source)
        self.assertIn("h20_lite_v3_matmul_4x4_steps", source)
        self.assertIn("{ VNPU_STEP_WRITE_DESCRIPTOR, 0, 0x28u, 0x3u, 0x0u, 0u },", source)
        self.assertNotIn("REG_", source)

        hw = gen_vchip.generate_header(spec)
        define = re.compile(r"^#define[ \t]+(\S+)[ \t]+(\S+)", re.M)
        hw_defs = dict(define.findall(hw))
        self.assertIn("#ifndef VNPU_H20_LITE_HW_DEFS_H", hw)
        self.assertEqual(hw_defs["VNPU_H20_LITE_SUBMISSION_BAR2_DESCRIPTOR"], "1")
        self.assertEqual(hw_defs["VNPU_H20_LITE_COMPLETION_MSI"], "1")
        self.assertEqual(hw_defs["VNPU_H20_LITE_DESC_MAGIC"], "0x56444553u")
        self.assertEqual(hw_defs["VNPU_H20_LITE_BAR2_RESERVED_OFFSET"], "0x3fff000u")
        self.assertEqual(hw_defs["VNPU_H20_LITE_IRQ_ERR_BITMASK"], "0x02")
        self.assertEqual(hw_defs["VNPU_H20_LITE_DESC_OFF_FLAGS"], "28u")
        self.assertEqual(hw_defs["VNPU_H20_LITE_DESC_OFFSET_REG"], "0x28u")
        self.assertEqual(hw_defs["VNPU_H20_LITE_DESC_LENGTH_REG"], "0x30u")
        self.assertEqual(hw_defs["VNPU_H20_LITE_REG_DESC_LEN_OFFSET"], "0x30")
        self.assertIn("[RW1C]", hw)

        proc = subprocess.run(
            [sys.executable, str(GEN), "validate", "--spec", str(V3_SPEC)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_v3_qemu_generation_succeeds_and_emits_async_msi_device(self):
        produced = [
            ROOT / "qnx" / "driver" / "generated" / f"v3_gen_smoke{suffix}"
            for suffix in ("_backend.h", "_backend.c", "_devctl.h")
        ]
        with tempfile.TemporaryDirectory() as directory:
            chip = Path(directory) / "v3_gen_smoke"
            chip.mkdir()
            spec_copy = _v3_spec()
            spec_copy["qemu_device_name"] = "vnpu-v3-smoke"
            (chip / "spec.json").write_text(json.dumps(spec_copy), encoding="utf-8")
            (chip / "recipe.json").write_text(json.dumps(_v3_recipe()), encoding="utf-8")
            qemu_c = chip / "dev.c"
            try:
                proc = subprocess.run(
                    [
                        sys.executable, str(GEN), "generate", "--spec", str(chip / "spec.json"),
                        "--header-out", str(chip / "generated" / "hw.h"),
                        "--qemu-c-out", str(qemu_c),
                    ],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
                text = qemu_c.read_text(encoding="utf-8")
                for needle in (
                    '#include "qemu/timer.h"',
                    '#include "hw/pci/msi.h"',
                    "QEMUTimer exec_timer;",
                    "QEMU_CLOCK_VIRTUAL",
                    'DEFINE_PROP_UINT64("exec-delay-ns"',
                    "VNPU_H20_LITE_REG_DESC_OFF_OFFSET",
                    "VNPU_H20_LITE_REG_DESC_LEN_OFFSET",
                    "VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET",
                    "msi_init(",
                    "msi_notify(",
                    "msi_uninit(",
                    "*vnpu_v3_smoke_reg(s, addr) &= ~v;",
                    "vnpu_h20_lite_register_model(",
                    "vnpu_h20_lite_schedule_complete(",
                    "vnpu_h20_lite_finish(",
                    "vnpu_h20_lite_bar2_span(",
                    "on_reg_ctrl_write",
                    "on_complete",
                ):
                    self.assertIn(needle, text, needle)
                for banned in (
                    '#include "qemu/bswap.h"',
                    "ldl_le_p",
                    "lduw_le_p",
                    "pending_desc",
                    "VNPU_H20_LITE_DESC_MAGIC",
                    "VNPU_H20_LITE_OP_NOP",
                    "VNPU_H20_LITE_OP_INT8_DOT_PRODUCT",
                    "VNPU_H20_LITE_OP_RELU",
                    "VNPU_H20_LITE_OP_MATMUL_4X4",
                ):
                    self.assertNotIn(banned, text, banned)
            finally:
                for path in produced:
                    path.unlink(missing_ok=True)
        self.assertFalse((V3_FIXTURE / "generated").exists())
        self.assertEqual(
            schema.contract_id(schema.load_and_validate(SPEC)),
            schema.contract_id(schema.load_and_validate(V3_SPEC)),
        )
        self.assertEqual(
            recipe.profile_id(_h20_recipe()),
            recipe.profile_id(_v3_recipe()),
        )

    def test_v3_mmio_poll_is_the_2_0_contract_restated(self):
        legacy = schema.normalize(_legacy_v2_spec())
        v3 = _as_mmio_poll_v3(legacy)
        self.assertEqual(schema.validate(schema.normalize(v3)), [])
        self.assertEqual(gen_vchip.generate_vnpu_pci_c(v3), gen_vchip.generate_vnpu_pci_c(legacy))
        self.assertNotEqual(schema.contract_id(v3), schema.contract_id(legacy))
        self.assertEqual(schema.semantic_contract(v3)["submission"], {"mode": "mmio_registers"})
        document = _legacy_v2_recipe()
        self.assertEqual(_recipe_errors(v3, document), [])
        v2_recipe = _copy(document)
        v2_recipe["schema_version"] = "2.0"
        self.assertEqual(_recipe_errors(legacy, v2_recipe), [])
        self.assertEqual(
            recipe.compile_backend(legacy, v2_recipe)["operations"],
            recipe.compile_backend(legacy, document)["operations"],
        )
        self.assertNotEqual(recipe.profile_id(v2_recipe), recipe.profile_id(document))

    def test_spec_v3_validation_negatives(self):
        legacy = _legacy_v2_spec()
        cases = []

        v2_sub = _copy(legacy)
        v2_sub["submission"] = {"mode": "mmio_registers"}
        cases.append((v2_sub, "submission: unknown field"))
        v2_rw1c = _copy(legacy)
        v2_rw1c["registers"].append({
            "name": "REG_IRQ_STATUS", "offset": "0x28", "access": "RW1C",
            "default": "0x0", "role": "gp_rw", "desc": "x",
        })
        cases.append((v2_rw1c, "RW1C requires schema_version '3.0'"))
        v2_role = _copy(legacy)
        v2_role["registers"].append({
            "name": "REG_DESC_OFF", "offset": "0x28", "access": "RW",
            "default": "0x0", "role": "desc_offset", "desc": "x",
        })
        cases.append((v2_role, "role 'desc_offset' requires schema_version '3.0'"))
        v2_msi = _copy(legacy)
        v2_msi["pcie"]["msi"]["enabled"] = True
        cases.append((v2_msi, "only false is supported"))

        def v3(mutate):
            spec = _v3_spec()
            mutate(spec)
            return spec

        cases.extend([
            (v3(lambda s: s.pop("submission")), "submission: required object"),
            (v3(lambda s: s.pop("completion")), "completion: required object"),
            (v3(lambda s: s["submission"].update(mode="ring")), "submission.mode"),
            (v3(lambda s: s["completion"].update(mode="intx")), "completion.mode"),
            (v3(lambda s: s["completion"].update(vector=0)), "completion.vector: unknown field"),
            (v3(lambda s: s["submission"].pop("descriptor")), "submission.descriptor: required"),
            (v3(lambda s: s["submission"]["descriptor"].update(version=0)), "version: must be in 1..0xffff"),
            (v3(lambda s: s["submission"]["descriptor"].update(magic="0x0")), "magic: must be in"),
            (v3(lambda s: s["submission"]["descriptor"].update(size=64)), "descriptor.size: unknown field"),
            (v3(lambda s: s["pcie"]["msi"].update(enabled=False)), "must be true for completion.mode 'msi'"),
            (v3(lambda s: s["registers"].remove(_reg(s, "irq_status"))), "missing required role 'irq_status'"),
            (v3(lambda s: s["registers"].remove(_reg(s, "desc_offset"))), "missing required role 'desc_offset'"),
            (v3(lambda s: s["registers"].remove(_reg(s, "desc_length"))), "missing required role 'desc_length'"),
            (v3(lambda s: _reg(s, "desc_length").update(access="RO")), "role 'desc_length' must be RW"),
            (v3(lambda s: _reg(s, "desc_length").update(role="desc_offset")), "role 'desc_offset' already used"),
            (v3(lambda s: _reg(s, "desc_length").update(offset="0x28")), "duplicates"),
            (v3(lambda s: _reg(s, "irq_status").update(access="RW")), "role 'irq_status' must be RW1C"),
            (v3(lambda s: _reg(s, "desc_offset").update(access="RW1C")), "RW1C is only allowed on"),
            (v3(lambda s: _reg(s, "irq_status")["bits"].pop("IRQ_ERR")), "missing required bit IRQ_ERR"),
            (v3(lambda s: _reg(s, "irq_status")["bits"].update(IRQ_FOO=5)), "unknown irq bit"),
            (v3(lambda s: _reg(s, "ctrl")["bits"].pop("CTRL_IRQ_EN")), "requires bit CTRL_IRQ_EN"),
            (v3(lambda s: _reg(s, "cycles").update(bits={"IRQ_X": 3})), "ctrl/status/irq_status"),
        ])
        poll_with_msi = _as_mmio_poll_v3(legacy)
        poll_with_msi["pcie"]["msi"]["enabled"] = True
        cases.append((poll_with_msi, "must be false for completion.mode 'poll'"))
        mmio_with_desc = _as_mmio_poll_v3(legacy)
        mmio_with_desc["submission"]["descriptor"] = {"magic": 1, "version": 1}
        cases.append((mmio_with_desc, "only valid with mode bar2_descriptor"))
        for role in ("desc_offset", "desc_length"):
            mmio_desc_role = _as_mmio_poll_v3(legacy)
            mmio_desc_role["registers"].append({
                "name": "REG_X", "offset": "0x28", "access": "RW",
                "default": "0x0", "role": role, "desc": "x",
            })
            cases.append((
                mmio_desc_role,
                f"role {role!r} is only valid with submission 'bar2_descriptor'",
            ))
            v2_desc_role = _copy(legacy)
            v2_desc_role["registers"].append(_copy(mmio_desc_role["registers"][-1]))
            cases.append((v2_desc_role, f"role {role!r} requires schema_version '3.0'"))
        mmio_missing_operand = _as_mmio_poll_v3(legacy)
        mmio_missing_operand["registers"] = [
            reg for reg in mmio_missing_operand["registers"] if reg["role"] != "src_a"
        ]
        cases.append((mmio_missing_operand, "missing required role 'src_a'"))
        bad_version = _copy(legacy)
        bad_version["schema_version"] = "2.5"
        cases.append((bad_version, "schema_version"))

        for spec, needle in cases:
            errors = _errors(spec)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))

        legacy_bitfields = _v3_spec()
        legacy_bitfields["bitfields"] = {"IRQ_DONE": "0x01", "IRQ_ERR": "0x02"}
        _reg(legacy_bitfields, "irq_status").pop("bits")
        normalized = schema.normalize(legacy_bitfields)
        self.assertEqual(_reg(normalized, "irq_status")["bits"], {"IRQ_DONE": 0, "IRQ_ERR": 1})

    def test_recipe_v2_actions_and_model_cross_validation(self):
        legacy_spec = schema.normalize(_legacy_v2_spec())
        spec = schema.load_and_validate(V3_SPEC)
        cases = []

        old = _v3_recipe()
        old["schema_version"] = "1.1"
        cases.append((spec, old, "write_descriptor requires recipe schema_version '2.0'"))
        old_wait = _minimal_recipe()
        old_wait["operations"][0]["steps"].insert(1, {
            "action": "wait_irq", "register": "REG_STATUS",
            "bits": ["STAT_DONE"], "timeout_ms": 5,
        })
        cases.append((legacy_spec, old_wait, "wait_irq requires recipe schema_version '2.0'"))

        desc_on_mmio = _minimal_recipe()
        desc_on_mmio["schema_version"] = "2.0"
        desc_on_mmio["operations"][0]["steps"][0] = {
            "action": "write_descriptor", "register": "REG_OP_TYPE", "hw_op": "OP_NOP",
        }
        cases.append((legacy_spec, desc_on_mmio, "requires submission 'bar2_descriptor'"))
        cases.append((legacy_spec, desc_on_mmio, "requires role 'desc_offset'"))
        wait_on_poll = _copy(old_wait)
        wait_on_poll["schema_version"] = "2.0"
        cases.append((legacy_spec, wait_on_poll, "requires completion 'msi'"))
        cases.append((legacy_spec, wait_on_poll, "requires role 'irq_status'"))

        steps = _v3_submit_steps()
        steps.insert(1, {"action": "write_arg", "register": "REG_DESC_OFF", "arg": "src_a"})
        cases.append((spec, _v3_inline_recipe(steps), "not valid with submission 'bar2_descriptor'"))
        steps = _v3_submit_steps()
        steps[0] = {"action": "write_hw_op", "register": "REG_DESC_OFF", "hw_op": "OP_NOP"}
        cases.append((spec, _v3_inline_recipe(steps), "write_hw_op is not valid with submission"))
        steps = _v3_submit_steps()
        del steps[2]
        cases.append((spec, _v3_inline_recipe(steps), "exactly one wait_irq, found 0"))
        steps = _v3_submit_steps()
        steps.insert(3, _copy(steps[2]))
        cases.append((spec, _v3_inline_recipe(steps), "exactly one wait_irq, found 2"))
        steps = _v3_submit_steps()
        steps[0], steps[2] = steps[2], steps[0]
        cases.append((spec, _v3_inline_recipe(steps), "wait_irq must follow the hw_op step"))
        steps = _v3_submit_steps()
        del steps[0]
        cases.append((spec, _v3_inline_recipe(steps), "exactly one write_hw_op or write_descriptor"))
        steps = _v3_submit_steps()
        steps.insert(0, _copy(steps[0]))
        cases.append((spec, _v3_inline_recipe(steps), "found 2"))
        steps = _v3_submit_steps()
        steps.insert(1, {"action": "set_bits", "register": "REG_IRQ_STATUS", "bits": ["IRQ_DONE"]})
        cases.append((spec, _v3_inline_recipe(steps), "is RW1C, set_bits would clear"))
        steps = _v3_submit_steps()
        steps[2]["register"] = "REG_STATUS"
        cases.append((spec, _v3_inline_recipe(steps), "wait_irq requires role 'irq_status'"))
        cases.append((spec, _v3_inline_recipe(steps), "IRQ_DONE is not a bit of REG_STATUS"))
        steps = _v3_submit_steps()
        steps[0]["register"] = "REG_CTRL"
        cases.append((spec, _v3_inline_recipe(steps), "write_descriptor requires role 'desc_offset'"))
        for value, needle in ((0, "non-zero"), (60001, "must be in 0..60000"), ("$t", "unknown placeholder")):
            steps = _v3_submit_steps()
            steps[2]["timeout_ms"] = value
            cases.append((spec, _v3_inline_recipe(steps), needle))
        steps = _v3_submit_steps()
        steps[2].pop("timeout_ms")
        cases.append((spec, _v3_inline_recipe(steps), "timeout_ms: required"))
        steps = _v3_submit_steps()
        steps[2]["max_iterations"] = 5
        cases.append((spec, _v3_inline_recipe(steps), "max_iterations: unknown field"))
        steps = _v3_submit_steps()
        steps[0]["flags"] = -1
        cases.append((spec, _v3_inline_recipe(steps), ".flags:"))
        lifecycle = _v3_recipe()
        lifecycle["lifecycle"]["init"].insert(0, _copy(_v3_submit_steps()[2]))
        cases.append((spec, lifecycle, "wait_irq is not valid in a lifecycle recipe"))
        override = _v3_recipe()
        override["templates"]["submit"]["steps"][0]["hw_op"] = "OP_NOP"
        cases.append((spec, override, "illegal override"))
        null_kernel = _v3_spec()
        next(
            op for op in null_kernel["compute_arch"]["supported_ops"]
            if op["name"] == "OP_RELU"
        )["kernel"] = None
        cases.append((null_kernel, _v3_recipe(), "OP_RELU kernel is null"))
        wrong_kernel = _v3_spec()
        next(
            op for op in wrong_kernel["compute_arch"]["supported_ops"]
            if op["name"] == "OP_MATMUL_4X4"
        )["kernel"] = "int8_relu"
        cases.append((wrong_kernel, _v3_recipe(), "incompatible with logical_op 'MATMUL_4X4'"))
        steps = _v3_submit_steps()
        steps[0]["register"] = "REG_DESC_LEN"
        cases.append((spec, _v3_inline_recipe(steps), "write_descriptor requires role 'desc_offset'"))
        old_spec_recipe = _legacy_v2_recipe()
        cases.append((spec, old_spec_recipe, "not valid with submission 'bar2_descriptor'"))

        for hw, document, needle in cases:
            errors = _recipe_errors(hw, document)
            self.assertTrue(any(needle in error for error in errors), (needle, errors))

        flagged = _v3_submit_steps()
        flagged[0]["flags"] = "0x80000001"
        compiled = recipe.compile_backend(spec, _v3_inline_recipe(flagged))
        self.assertEqual(compiled["operations"][0]["steps"][0]["bit_mask"], 0x80000001)
        self.assertEqual(
            _recipe_errors(spec, _v3_recipe()), [],
            "write_imm on a RW1C register is the legal way to clear stale bits",
        )

    def test_v3_semantic_ids_track_new_fields(self):
        spec = _v3_spec()
        document = _v3_recipe()
        hardware = schema.contract_id(spec)
        profile = recipe.profile_id(document)
        contract = schema.semantic_contract(spec)
        self.assertEqual(contract["completion"], {"mode": "msi"})
        self.assertEqual(contract["submission"]["bar2_reserved"], {"offset": 0x3FFF000, "size": 4096})
        self.assertEqual(len(contract["submission"]["descriptor"]["layout"]), 9)
        self.assertEqual(contract["submission"]["descriptor"]["offset_reg"], 0x28)
        self.assertEqual(contract["submission"]["descriptor"]["length_reg"], 0x30)

        prose = _copy(spec)
        prose["description"] = "other"
        prose["submission"]["descriptor"]["magic"] = 0x56444553
        self.assertEqual(schema.contract_id(prose), hardware)
        for mutate in (
            lambda s: s["submission"]["descriptor"].update(magic="0x56444554"),
            lambda s: s["submission"]["descriptor"].update(version=2),
            lambda s: s["pcie"].update(bar2_vram_size_mb=32),
            lambda s: _reg(s, "irq_status")["bits"].update(IRQ_ERR=4),
            lambda s: _reg(s, "irq_status").update(offset="0x34"),
            lambda s: _reg(s, "desc_length").update(offset="0x34"),
            lambda s: _reg(s, "desc_offset").update(offset="0x34"),
        ):
            changed = _copy(spec)
            mutate(changed)
            self.assertEqual(schema.validate(schema.normalize(changed)), [])
            self.assertNotEqual(schema.contract_id(changed), hardware)

        reordered = _copy(document)
        wait = reordered["templates"]["submit"]["steps"][2]
        wait["bits"].reverse()
        wait["timeout_ms"] = "0x3e8"
        reordered["templates"]["submit"]["steps"][0]["flags"] = 0
        self.assertEqual(recipe.profile_id(reordered), profile)
        for mutate in (
            lambda d: d["templates"]["submit"]["steps"][2].update(timeout_ms=500),
            lambda d: d["templates"]["submit"]["steps"][2].update(timeout_ms=60000),
            lambda d: d["templates"]["submit"]["steps"][0].update(flags=1),
        ):
            changed = _copy(document)
            mutate(changed)
            self.assertEqual(_recipe_errors(spec, changed), [])
            self.assertNotEqual(recipe.profile_id(changed), profile)
            self.assertNotEqual(
                recipe.combined_id(spec, changed), recipe.combined_id(spec, document)
            )

    def test_v3_recipe_requires_ordered_status_start_and_full_irq_mask(self):
        spec = _v3_spec()

        def errors_for(steps: list) -> list[str]:
            return _recipe_errors(spec, _v3_inline_recipe(steps))

        def action_index(steps: list, action: str) -> int:
            return next(i for i, s in enumerate(steps) if s["action"] == action)

        # Positive: the canonical order, either bit spelling, extra cycles read.
        self.assertEqual(errors_for(_v3_submit_steps()), [])
        reversed_bits = _v3_submit_steps()
        reversed_bits[2]["bits"] = ["IRQ_ERR", "IRQ_DONE"]
        self.assertEqual(errors_for(reversed_bits), [])
        with_cycles = _v3_submit_steps()
        with_cycles.insert(
            4, {"action": "read_result", "register": "REG_EXEC_CYCLES", "result": "cycles"}
        )
        self.assertEqual(errors_for(with_cycles), [])

        def expect(steps: list, needle: str) -> None:
            found = errors_for(steps)
            self.assertTrue(any(needle in error for error in found), (needle, found))

        no_status = [s for s in _v3_submit_steps() if s["action"] != "read_result"]
        expect(no_status, "exactly one read_result status is required, found 0")

        two_status = _v3_submit_steps()
        two_status.insert(4, dict(two_status[3]))
        expect(two_status, "exactly one read_result status is required, found 2")

        early_status = _v3_submit_steps()
        early_status[2], early_status[3] = early_status[3], early_status[2]
        expect(early_status, "read_result status must follow the completion step")

        # A status read of a non-status register is not a status read.
        wrong_register = _v3_submit_steps()
        wrong_register[3]["register"] = "REG_EXEC_CYCLES"
        expect(wrong_register, "requires role 'status'")

        no_start = [
            s for s in _v3_submit_steps()
            if not (s["action"] == "set_bits" and s["register"] == "REG_CTRL")
        ]
        expect(no_start, "exactly one set_bits CTRL_START")

        two_starts = _v3_submit_steps()
        two_starts.insert(2, dict(two_starts[1]))
        expect(two_starts, "exactly one set_bits CTRL_START on the ctrl register is required, found 2")

        start_first = _v3_submit_steps()
        start_first[0], start_first[1] = start_first[1], start_first[0]
        expect(start_first, "CTRL_START must follow write_descriptor")

        start_late = _v3_submit_steps()
        start_late[1], start_late[2] = start_late[2], start_late[1]
        expect(start_late, "CTRL_START must precede the completion step")

        # IRQ_EN is a ctrl bit but not the doorbell.
        not_start = _v3_submit_steps()
        not_start[1]["bits"] = ["CTRL_IRQ_EN"]
        expect(not_start, "exactly one set_bits CTRL_START")

        for kept in ("IRQ_DONE", "IRQ_ERR"):
            partial = _v3_submit_steps()
            partial[2]["bits"] = [kept]
            missing = "IRQ_ERR" if kept == "IRQ_DONE" else "IRQ_DONE"
            expect(partial, f"wait_irq must include {missing}")

        # The shipped recipe obeys the same rules.
        shipped = _h20_recipe()
        steps = shipped["templates"]["submit"]["steps"]
        self.assertLess(action_index(steps, "write_descriptor"), action_index(steps, "set_bits"))
        self.assertLess(action_index(steps, "set_bits"), action_index(steps, "wait_irq"))
        self.assertLess(action_index(steps, "wait_irq"), action_index(steps, "read_result"))
        self.assertEqual(_recipe_errors(schema.load_and_validate(SPEC), shipped), [])

    def test_poll_recipe_requires_status_after_the_poll(self):
        tiny_spec = schema.load_and_validate(TINY)
        tiny = json.loads((TINY.parent / "recipe.json").read_text(encoding="utf-8"))
        self.assertEqual(_recipe_errors(tiny_spec, tiny), [])

        def mutated(mutate) -> list[str]:
            document = json.loads(json.dumps(tiny))
            for operation in document["operations"]:
                steps = operation.get("steps")
                if steps is None:
                    steps = document["templates"][operation["template"]]["steps"]
                mutate(steps)
                break
            else:
                self.fail("recipe has no operations")
            return _recipe_errors(tiny_spec, document)

        def drop_status(steps: list) -> None:
            steps[:] = [
                s for s in steps
                if not (s["action"] == "read_result" and s["result"] == "status")
            ]

        def status_before_poll(steps: list) -> None:
            poll = next(i for i, s in enumerate(steps) if s["action"].startswith("poll_"))
            status = next(
                i for i, s in enumerate(steps)
                if s["action"] == "read_result" and s["result"] == "status"
            )
            steps[poll], steps[status] = steps[status], steps[poll]

        found = mutated(drop_status)
        self.assertTrue(any("exactly one read_result status" in e for e in found), found)
        found = mutated(status_before_poll)
        self.assertTrue(
            any("read_result status must follow the completion step" in e for e in found),
            found,
        )
        # A legacy synchronous recipe still needs its status read.
        legacy = _minimal_recipe()
        legacy["operations"][0]["steps"] = [
            s for s in legacy["operations"][0]["steps"] if s["action"] != "read_result"
        ]
        found = _recipe_errors(schema.normalize(_legacy_v2_spec()), legacy)
        self.assertTrue(any("exactly one read_result status" in e for e in found), found)

    def test_resmgr_recovers_cancelled_jobs_and_dispatches_every_message(self):
        core = (ROOT / "qnx" / "driver" / "core" / "vnpu_resmgr.c").read_text(
            encoding="utf-8"
        )
        # Cancel marks recovery; reset then init quiesce before the next command.
        cancel = core.split("static void cancel_inflight", 1)[1].split(
            "static int submit_errno", 1
        )[0]
        self.assertIn("mark_recovery(reason)", cancel)
        recover = core.split("static int recover_device", 1)[1].split(
            "static void recover_if_needed", 1
        )[0]
        self.assertLess(recover.index("reset_steps"), recover.index("init_steps"))
        self.assertIn("needs_recovery = 0", recover)
        self.assertLess(
            recover.index("RECOVERY FAIL"), recover.index("needs_recovery = 0")
        )
        self.assertIn("reset_count == 0", recover)
        for call in (
            'cancel_inflight(ETIMEDOUT, 1, "timeout")',
            'cancel_inflight(EINTR, 0, "unblock")',
            'cancel_inflight(EINTR, 1, "close")',
            'cancel_inflight(EINTR, 1, "stop")',
        ):
            self.assertIn(call, core)
        devctl = core.split("static int io_devctl", 1)[1].split("static int map_bars", 1)[0]
        self.assertEqual(devctl.count("device_ready()"), 5)
        self.assertNotIn("bar_busy", core)
        submit = devctl.split("case DCMD_VNPU_SUBMIT_OP", 1)[1]
        self.assertLess(submit.index("device_ready()"), submit.index("submit->status = 0"))
        self.assertIn("submit->cycles = 0", submit)
        self.assertLess(submit.index("submit->cycles = 0"), submit.index("submit_msi("))
        # InterruptMask/Unmask: first argument is reserved and must be zero.
        self.assertNotIn("irq_vector, irq_id", core)
        self.assertIn("InterruptMask(0, irq_id)", core)
        self.assertIn("InterruptUnmask(0, irq_id)", core)
        # A received context is dispatched before the stop flag is honoured.
        loop = core.split("received = dispatch_block(ctp)", 1)[1].split(
            "cancel_inflight(EINTR, 1", 1
        )[0]
        not_null = loop.split("if (received == NULL)", 1)[1].split("ctp = received", 1)
        self.assertIn("stop_requested", not_null[0])
        self.assertIn("dispatch_handler(ctp)", not_null[1])
        self.assertNotIn("stop_requested", not_null[1])

    def test_v3_backend_compiles_and_links_against_abi(self):
        spec = schema.load_and_validate(V3_SPEC)
        compiled = recipe.compile_backend(spec, _v3_recipe())
        header, source = gen_vchip.render_backend("h20_lite_v3", compiled)
        check = r'''
#include <stdio.h>
#include "h20_lite_v3_backend.h"
int main(void)
{
    const vnpu_step_t *s = vnpu_backend.ops[0].steps;
    if (vnpu_backend.submission != VNPU_SUBMISSION_BAR2_DESCRIPTOR) return 1;
    if (vnpu_backend.completion != VNPU_COMPLETION_MSI) return 2;
    if (vnpu_backend.descriptor.size != VNPU_DESC_SIZE) return 3;
    if (vnpu_backend.descriptor.bar2_offset != vnpu_backend.bar2_reserved_offset) return 4;
    if (vnpu_backend.descriptor.offset_reg != 0x28u) return 9;
    if (vnpu_backend.descriptor.length_reg != 0x30u) return 10;
    if (s[0].reg_offset != vnpu_backend.descriptor.offset_reg) return 11;
    if (vnpu_backend.op_count != 4u) return 12;
    if (vnpu_backend.bar2_reserved_size != VNPU_BAR2_RESERVED_SIZE) return 5;
    if (vnpu_backend.irq.status_offset != 0x2cu || vnpu_backend.irq.err_mask != 0x2u) return 6;
    if (s[0].op != VNPU_STEP_WRITE_DESCRIPTOR || s[2].op != VNPU_STEP_WAIT_IRQ) return 7;
    if (s[2].max_iterations != 1000u) return 8;
    puts("abi ok");
    return 0;
}
'''
        tiny_check = r'''
#include "tiny_mlp_backend.h"
int main(void)
{
    return vnpu_backend.submission != VNPU_SUBMISSION_MMIO_REGISTERS
        || vnpu_backend.completion != VNPU_COMPLETION_POLL
        || vnpu_backend.bar2_reserved_size != 0u
        || vnpu_backend.descriptor.size != 0u;
}
'''
        with tempfile.TemporaryDirectory(prefix="vnpu-abi-") as directory:
            work = Path(directory)
            (work / "h20_lite_v3_backend.h").write_text(header, encoding="utf-8")
            (work / "h20_lite_v3_backend.c").write_text(source, encoding="utf-8")
            (work / "check.c").write_text(check, encoding="utf-8")
            (work / "tiny_check.c").write_text(tiny_check, encoding="utf-8")
            generated = ROOT / "qnx" / "driver" / "generated"
            builds = (
                ("v3", [work / "check.c", work / "h20_lite_v3_backend.c"], "abi ok"),
                ("tiny", [work / "tiny_check.c", generated / "tiny_mlp_backend.c"], ""),
            )
            for name, sources, expected in builds:
                binary = work / name
                proc = subprocess.run(
                    [
                        "gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-I", str(work),
                        "-I", str(generated),
                        "-I", str(ROOT / "qnx" / "driver"),
                        "-I", str(ROOT / "qnx" / "driver" / "core"),
                        "-o", str(binary), *map(str, sources),
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, (name, proc.stderr))
                run = subprocess.run([str(binary)], capture_output=True, text=True, check=False)
                self.assertEqual(run.returncode, 0, (name, run.stdout, run.stderr))
                self.assertIn(expected, run.stdout)


class TestShellModelBoundary(unittest.TestCase):
    def test_boundary_scan_no_compute_or_descriptor_decode_in_generator_or_shells(self):
        self.assertFalse(
            (ROOT / "tools" / "kernels.py").exists(),
            "tools/kernels.py must be removed; compute belongs only in handwritten models",
        )
        gen_text = GEN.read_text(encoding="utf-8")
        self.assertNotRegex(gen_text, r"^\s*(?:import|from)\s+kernels\b", msg="gen_vchip imports kernels")
        for forbidden in (
            "KernelContext",
            "ldl_le_p",
            "lduw_le_p",
            "pending_desc",
            "pending_op",
            "ranges_overlap",
            "range_oob",
            "qemu/bswap.h",
            "Bmat",
        ):
            self.assertNotIn(forbidden, gen_text, f"tools/gen_vchip.py contains {forbidden}")

        shell_banned = (
            "qemu/bswap.h",
            "ldl_le_p",
            "lduw_le_p",
            "pending_desc",
            "pending_op",
            "pending_n",
            "pending_a",
            "pending_b",
            "pending_d",
            "ranges_overlap",
            "range_oob",
            "_OP_NOP",
            "_OP_INT8_DOT_PRODUCT",
            "_OP_RELU",
            "_OP_MATMUL_4X4",
            "_DESC_MAGIC",
            "_DESC_VERSION",
            "_DESC_SIZE",
            "_DESC_OFF_MAGIC",
            "_DESC_OFF_VERSION",
            "_DESC_OFF_OPCODE",
            "_DESC_OFF_LEN",
            "_DESC_OFF_SRC_A",
            "_DESC_OFF_SRC_B",
            "_DESC_OFF_DST",
            "BAR2_RESERVED_OFFSET",
            "__attribute__((weak))",
            "weak",
            "for (",
        )
        for stem in ("h20_lite", "tiny_mlp"):
            shell_path = QEMU_GEN / f"vnpu_{stem}.c"
            shell_text = shell_path.read_text(encoding="utf-8")
            for forbidden in shell_banned:
                self.assertNotIn(forbidden, shell_text, f"{shell_path.name} contains {forbidden}")

            manifest = json.loads(
                (ROOT / "chips" / stem / "generated" / "manifest.json").read_text(encoding="utf-8")
            )
            for out in manifest["generated_outputs"]:
                self.assertNotIn("models/", out, f"model leaked into {stem} manifest")
                self.assertNotIn("_model.c", out, f"model leaked into {stem} manifest")

        h20_model = (
            ROOT / "qemu" / "device" / "models" / "h20_lite" / "vnpu_h20_lite_model.c"
        ).read_text(encoding="utf-8")
        mlp_model = (
            ROOT / "qemu" / "device" / "models" / "tiny_mlp" / "vnpu_tiny_mlp_model.c"
        ).read_text(encoding="utf-8")

        for label, text, chip_upper, prefix in (
            ("h20_lite", h20_model, "VNPU_H20_LITE", "vnpu_h20_lite"),
            ("tiny_mlp", mlp_model, "VNPU_TINY_MLP", "vnpu_tiny_mlp"),
        ):
            for op in (
                f"{chip_upper}_OP_NOP",
                f"{chip_upper}_OP_INT8_DOT_PRODUCT",
                f"{chip_upper}_OP_RELU",
                f"{chip_upper}_OP_MATMUL_4X4",
            ):
                self.assertIn(op, text, (label, op))
            self.assertIn(f"{prefix}_register_model(", text, label)
            self.assertIn(f"{prefix}_bar2_span(", text, label)
            self.assertIn(f"{prefix}_bar0_read(", text, label)
            self.assertIn(f"{prefix}_finish(", text, label)
            for forbidden in (
                "memory_region_get_ram_ptr",
                '#include "qemu/',
                '#include "hw/',
                "__attribute__((weak))",
            ):
                self.assertNotIn(forbidden, text, (label, forbidden))

        for needle in (
            "VNPU_H20_LITE_DESC_MAGIC",
            "VNPU_H20_LITE_DESC_OFF_OPCODE",
            "vnpu_h20_lite_get_model_data(",
            "vnpu_h20_lite_set_model_data(",
            "vnpu_h20_lite_schedule_complete(",
        ):
            self.assertIn(needle, h20_model, needle)

    def test_generated_headers_compile_standalone_c11(self):
        with tempfile.TemporaryDirectory(prefix="vnpu-hdr-") as directory:
            work = Path(directory)
            for stem, spec_path in (("h20_lite", SPEC), ("tiny_mlp", TINY)):
                spec = json.loads(spec_path.read_text(encoding="utf-8"))
                prefix = spec["chip_name"].lower()
                header = f"vnpu_{stem}_hw_defs.h"
                checks = [
                    f'#include "{header}"',
                    f"static const {prefix}_model_ops_t ops_zero = {{ 0 }};",
                    f"void check_{stem}_abi(void);",
                    f"void check_{stem}_abi(void)",
                    "{",
                    f"    {prefix}_model_ops_t ops = ops_zero;",
                    "    (void)ops.on_realize;",
                    "    (void)ops.on_exit;",
                    "    (void)ops.on_reset;",
                    "    (void)ops.on_complete;",
                ]
                for reg in spec["registers"]:
                    reg_lower = reg["name"].lower()
                    checks.append(f"    (void)ops.on_{reg_lower}_read;")
                    checks.append(f"    (void)ops.on_{reg_lower}_write;")
                checks.extend([
                    f"    (void)&{prefix}_register_model;",
                    f"    (void)&{prefix}_bar0_read;",
                    f"    (void)&{prefix}_bar0_write;",
                    f"    (void)&{prefix}_bar2_span;",
                    f"    (void)&{prefix}_get_model_data;",
                    f"    (void)&{prefix}_set_model_data;",
                    f"    (void)&{prefix}_schedule_complete;",
                    f"    (void)&{prefix}_finish;",
                    "}",
                ])
                src = work / f"check_{stem}.c"
                src.write_text("\n".join(checks) + "\n", encoding="utf-8")
                proc = subprocess.run(
                    [
                        "gcc",
                        "-std=c11",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-pedantic",
                        "-Wstrict-prototypes",
                        "-Wmissing-prototypes",
                        "-c",
                        str(src),
                        "-I",
                        str(QEMU_GEN),
                        "-o",
                        str(work / f"check_{stem}.o"),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, (stem, proc.stderr))

    def test_handwritten_models_compile_standalone_without_qemu_headers(self):
        with tempfile.TemporaryDirectory(prefix="vnpu-model-") as directory:
            work = Path(directory)
            for stem in ("h20_lite", "tiny_mlp"):
                model = ROOT / "qemu" / "device" / "models" / stem / f"vnpu_{stem}_model.c"
                proc = subprocess.run(
                    [
                        "gcc",
                        "-std=gnu11",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-Wstrict-prototypes",
                        "-Wmissing-prototypes",
                        "-Wshadow",
                        "-c",
                        str(model),
                        "-I",
                        str(QEMU_GEN),
                        "-o",
                        str(work / f"vnpu_{stem}_model.o"),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, (stem, proc.stderr))

    def test_generated_shells_compile_and_link_without_any_model(self):
        with tempfile.TemporaryDirectory(prefix="vnpu-shell-") as directory:
            work = Path(directory)
            stubs = work / "stubs"
            _write_qemu_stub_headers(stubs)

            cases = (
                (
                    "h20_lite",
                    "vnpu_h20_lite",
                    "VNPU_H20_LITE",
                    "VNPU_H20_LITE_REG_CTRL_OFFSET",
                    "VNPU_H20_LITE_REG_STATUS_OFFSET",
                    "VNPU_H20_LITE_REG_DESC_OFF_OFFSET",
                    "on_reg_ctrl_write",
                    "on_reg_desc_off_read",
                    True,
                ),
                (
                    "tiny_mlp",
                    "vnpu_tiny_mlp",
                    "VNPU_TINY_MLP",
                    "VNPU_TINY_MLP_REG_CMD_OFFSET",
                    "VNPU_TINY_MLP_REG_STATE_OFFSET",
                    "VNPU_TINY_MLP_REG_SCRATCH0_OFFSET",
                    "on_reg_cmd_write",
                    "on_reg_scratch0_read",
                    False,
                ),
            )
            for (
                stem,
                prefix,
                chip,
                ctrl_off,
                stat_off,
                rw_off,
                ctrl_write_hook,
                rw_read_hook,
                is_async,
            ) in cases:
                harness = f'''
#include <assert.h>
#include <stdlib.h>
#include "qemu/osdep.h"
#include "qemu/timer.h"
#include "hw/pci/pci_device.h"
#include "hw/pci/msi.h"
#include "vnpu_{stem}_hw_defs.h"

const TypeInfo *stub_registered_type = NULL;
int64_t stub_virtual_ns = 1000;
uint8_t *stub_bar2_ram = NULL;
const MemoryRegionOps *stub_bar0_ops = NULL;
void *stub_bar0_opaque = NULL;
int stub_msi_notifies = 0;
bool stub_msi_on = true;

extern void stub_run_type_init(void);

static int g_ctrl_writes = 0;
static int g_resets = 0;
static int g_completes = 0;
static int g_realizes = 0;
static int g_exits = 0;
static int g_marker = 42;

static void mock_realize({prefix}_dev_t *dev)
{{
    g_realizes++;
    {prefix}_set_model_data(dev, &g_marker);
}}

static void mock_exit({prefix}_dev_t *dev)
{{
    g_exits++;
    assert({prefix}_get_model_data(dev) == &g_marker);
    {prefix}_set_model_data(dev, NULL);
}}

static void mock_reset({prefix}_dev_t *dev, bool hard_reset)
{{
    (void)dev;
    (void)hard_reset;
    g_resets++;
}}

static void mock_complete({prefix}_dev_t *dev)
{{
    g_completes++;
    {prefix}_finish(dev, false, 7);
}}

static void mock_ctrl_write({prefix}_dev_t *dev, uint32_t val)
{{
    g_ctrl_writes++;
    if (val & {chip}_CTRL_START_BITMASK) {{
        {prefix}_bar2_span_t span = {prefix}_bar2_span(dev);
        assert(span.data == stub_bar2_ram && span.size == (size_t){chip}_BAR2_SIZE);
        {prefix}_schedule_complete(dev);
    }}
}}

static uint32_t mock_rw_read({prefix}_dev_t *dev, uint32_t current_val)
{{
    (void)dev;
    return current_val ^ 0x1111u;
}}

int main(void)
{{
    PCIDeviceClass klass;
    Error *err = NULL;
    void *obj;

    stub_bar2_ram = calloc(1, (size_t){chip}_BAR2_SIZE);
    assert(stub_bar2_ram != NULL);

    stub_run_type_init();
    assert(stub_registered_type != NULL);

    memset(&klass, 0, sizeof(klass));
    stub_registered_type->class_init((ObjectClass *)&klass, NULL);

    obj = calloc(1, stub_registered_type->instance_size);
    assert(obj != NULL);
    stub_registered_type->instance_init((Object *)obj);

    /* Phase A: no model registered -> all hooks are NULL no-ops. */
    klass.realize((PCIDevice *)obj, &err);
    assert(err == NULL);
    stub_bar0_ops->write(stub_bar0_opaque, {rw_off}, 0x1234u, 4);
    assert(stub_bar0_ops->read(stub_bar0_opaque, {rw_off}, 4) == 0x1234u);
    stub_bar0_ops->write(stub_bar0_opaque, {ctrl_off}, {chip}_CTRL_START_BITMASK, 4);
    assert(stub_bar0_ops->read(stub_bar0_opaque, {stat_off}, 4) == 0u);
    stub_bar0_ops->write(stub_bar0_opaque, {ctrl_off}, {chip}_CTRL_RESET_BITMASK, 4);
    klass.exit((PCIDevice *)obj);

    /* Phase B: register a mock model and verify dispatch + accessors. */
    {prefix}_model_ops_t ops = {{
        .on_realize = mock_realize,
        .on_exit = mock_exit,
        .on_reset = mock_reset,
        .on_complete = mock_complete,
        .{ctrl_write_hook} = mock_ctrl_write,
        .{rw_read_hook} = mock_rw_read,
    }};
    {prefix}_register_model(&ops);
    klass.realize((PCIDevice *)obj, &err);
    assert(g_realizes == 1);
    stub_bar0_ops->write(stub_bar0_opaque, {rw_off}, 0x2222u, 4);
    assert(stub_bar0_ops->read(stub_bar0_opaque, {rw_off}, 4) == (0x2222u ^ 0x1111u));
    stub_bar0_ops->write(stub_bar0_opaque, {ctrl_off}, {chip}_CTRL_START_BITMASK, 4);
    assert(g_ctrl_writes == 1);
    {"assert(g_completes == 0); assert(stub_bar0_ops->read(stub_bar0_opaque, " + stat_off + ", 4) == " + chip + "_STAT_BUSY_BITMASK);" if is_async else "assert(g_completes == 1); assert(stub_bar0_ops->read(stub_bar0_opaque, " + stat_off + ", 4) == " + chip + "_STAT_DONE_BITMASK);"}
    stub_bar0_ops->write(stub_bar0_opaque, {ctrl_off}, {chip}_CTRL_RESET_BITMASK, 4);
    assert(g_resets == 1);
    klass.parent_class.reset((DeviceState *)obj);
    assert(g_resets == 2);
    klass.exit((PCIDevice *)obj);
    assert(g_exits == 1);

    free(obj);
    free(stub_bar2_ram);
    return 0;
}}
'''
                main_c = work / f"main_{stem}.c"
                main_c.write_text(harness, encoding="utf-8")
                binary = work / f"shell_only_{stem}"
                proc = subprocess.run(
                    [
                        "gcc",
                        "-std=c11",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-I",
                        str(QEMU_GEN),
                        "-I",
                        str(stubs),
                        "-o",
                        str(binary),
                        str(QEMU_GEN / f"vnpu_{stem}.c"),
                        str(main_c),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, (stem, proc.stderr))
                run = subprocess.run([str(binary)], capture_output=True, text=True, check=False)
                self.assertEqual(run.returncode, 0, (stem, run.stdout, run.stderr))


if __name__ == "__main__":
    unittest.main(verbosity=2)
