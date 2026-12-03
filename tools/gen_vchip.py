#!/usr/bin/env python3
"""Generate QEMU/QNX artifacts from a hardware spec and a software recipe.

CLI:
  gen_vchip.py validate --spec <path> [--recipe <path>]
  gen_vchip.py generate --spec <path> [--recipe <path>] [--check]
  gen_vchip.py install-qemu --qemu-dir <qemu-src>
  gen_vchip.py --spec ...     # legacy generate flags, kept for L1 tests

The QEMU device is generated from the hardware spec. The QNX Resource
Manager core is handwritten; this tool emits only the chip descriptor and
resolved recipe tables that the core executes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import recipe
import schema

ROOT = Path(__file__).resolve().parent.parent
GENERATOR_VERSION = "4.1"
STEP_C = {
    "write_arg": "VNPU_STEP_WRITE_ARG",
    "write_imm": "VNPU_STEP_WRITE_IMM",
    "write_hw_op": "VNPU_STEP_WRITE_HW_OP",
    "set_bits": "VNPU_STEP_SET_BITS",
    "clear_bits": "VNPU_STEP_CLEAR_BITS",
    "poll_any": "VNPU_STEP_POLL_ANY",
    "poll_all": "VNPU_STEP_POLL_ALL",
    "read_result": "VNPU_STEP_READ_RESULT",
    "read_expect": "VNPU_STEP_READ_EXPECT",
    "end": "VNPU_STEP_END",
    "write_descriptor": "VNPU_STEP_WRITE_DESCRIPTOR",
    "wait_irq": "VNPU_STEP_WAIT_IRQ",
}
SUBMISSION_C = {
    schema.SUBMISSION_MMIO: "VNPU_SUBMISSION_MMIO_REGISTERS",
    schema.SUBMISSION_DESCRIPTOR: "VNPU_SUBMISSION_BAR2_DESCRIPTOR",
}
COMPLETION_C = {
    schema.COMPLETION_POLL: "VNPU_COMPLETION_POLL",
    schema.COMPLETION_MSI: "VNPU_COMPLETION_MSI",
}
ARG_C = {
    "src_a": "VNPU_ARG_SRC_A",
    "src_b": "VNPU_ARG_SRC_B",
    "dst": "VNPU_ARG_DST",
    "len": "VNPU_ARG_LEN",
}
RESULT_C = {
    "status": "VNPU_RESULT_STATUS",
    "cycles": "VNPU_RESULT_CYCLES",
}
LOGICAL_C = {
    "NOP": "VNPU_API_OP_NOP",
    "INT8_DOT": "VNPU_API_OP_INT8_DOT",
    "RELU": "VNPU_API_OP_RELU",
    "MATMUL_4X4": "VNPU_API_OP_MATMUL_4X4",
}
LOGICAL_SYMBOL = {
    "NOP": "nop",
    "INT8_DOT": "int8_dot",
    "RELU": "relu",
    "MATMUL_4X4": "matmul_4x4",
}
MARKER_BEGIN = "# --- qnx-vnpu-gen begin ---"
MARKER_END = "# --- qnx-vnpu-gen end ---"
EDU_HIJACK = "system_ss.add(when: 'CONFIG_EDU', if_true: files('vnpu_pci.c'))"
EDU_STOCK = "system_ss.add(when: 'CONFIG_EDU', if_true: files('edu.c'))"
# Pre-canonical names an older install-qemu copied into hw/misc.
LEGACY_QEMU_INSTALLS = ("vnpu_pci.c", "hw_defs.h", "vnpu_tiny_mlp_hw_defs.h")


class ChipView:
    def __init__(self, spec: dict, header: str | None = None):
        self.spec = spec
        self.chip = spec["chip_name"].upper()
        self.dev = spec.get("qemu_device_name", "vnpu-pci")
        self.type_macro = "TYPE_" + self.dev.replace("-", "_").upper()
        self.class_sym = self.dev.replace("-", "_").upper()
        self.state = "".join(p.capitalize() for p in self.dev.split("-")) + "State"
        self.fn = self.dev.replace("-", "_")
        self.abi_prefix = self.chip.lower()
        self.header = header or hw_header_name(chip_stem(spec))
        self.desc = spec.get("description") or "Virtual NPU PCI endpoint (generated)"
        self.by_role: dict[str, dict] = {}
        self.multi: dict[str, list[dict]] = {"gp_rw": [], "gp_ro": []}
        for reg in spec["registers"]:
            role = reg.get("role")
            if role in self.multi:
                self.multi[role].append(reg)
            elif role:
                self.by_role[role] = reg

    def bar0_min(self) -> int:
        offs = [
            schema.parse_int(r["offset"], f"{r.get('name', '?')}.offset")
            for r in self.spec["registers"]
        ]
        return max(offs) + 4 if offs else 0x28

    def off(self, role: str) -> str:
        return f"{self.chip}_{self.by_role[role]['name']}_OFFSET"

    def default(self, role: str) -> str:
        return f"{self.chip}_{self.by_role[role]['name']}_DEF"

    def reg_off(self, reg: dict) -> str:
        return f"{self.chip}_{reg['name']}_OFFSET"

    def reg_def(self, reg: dict) -> str:
        return f"{self.chip}_{reg['name']}_DEF"

    def bit(self, name: str) -> str:
        return f"{self.chip}_{name}_BITMASK"

    def op(self, name: str) -> str:
        return f"{self.chip}_{name}"

    def has(self, role: str) -> bool:
        return role in self.by_role

    def ctrl_has(self, bit: str) -> bool:
        bits = self.by_role["ctrl"].get("bits") or {}
        return bit in bits


def _c_string(value: str) -> str:
    """Escape arbitrary Unicode as a portable C string-literal body."""
    out: list[str] = []
    for byte in value.encode("utf-8"):
        if byte == 0x22:
            out.append(r"\"")
        elif byte == 0x5C:
            out.append(r"\\")
        elif 0x20 <= byte <= 0x7E:
            out.append(chr(byte))
        else:
            out.append(f"\\{byte:03o}")
    return "".join(out)


def _c_comment(value: str) -> str:
    """Keep spec prose inside one generated C comment."""
    return _c_string(value).replace("*/", "* /")


def _bitfields_items(spec: dict):
    """Header masks always come from normalized register bits, not the legacy map."""
    items = []
    for reg in spec.get("registers", []):
        if not isinstance(reg, dict):
            continue
        for name, pos in (reg.get("bits") or {}).items():
            try:
                if isinstance(pos, bool):
                    raise TypeError
                items.append((name, schema.bitmask_hex(int(pos))))
            except (TypeError, ValueError):
                continue
    return items


def generate_header(spec):
    """The one hardware header per chip, shared by QEMU and QNX raw tests."""
    chip_name = spec["chip_name"].upper()
    guard = f"{chip_name}_HW_DEFS_H"

    lines = [
        "/* Auto-generated by QNX-vNPU-Gen. Do not edit. */",
        f"/* Shared QEMU/QNX hardware definitions | Source Chip: {spec['chip_name']} */",
        "/* Edit chips/<name>/spec.json and re-run tools/gen_vchip.py */",
        "",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdbool.h>",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
        "/* ================= PCIe Configuration ================= */",
        f"#define {chip_name}_VENDOR_ID        {spec['pcie']['vendor_id']}",
        f"#define {chip_name}_DEVICE_ID        {spec['pcie']['device_id']}",
        f"#define {chip_name}_REVISION_ID      {spec['pcie']['revision_id']}",
        f"#define {chip_name}_BAR0_SIZE        {spec['pcie']['bar0_mmio_size_bytes']}ULL",
        f"#define {chip_name}_BAR2_SIZE        ({spec['pcie']['bar2_vram_size_mb']}ULL * 1024 * 1024)",
        "",
        "/* ================= Compute Architecture ================= */",
        f"#define {chip_name}_MAC_UNITS        {spec['compute_arch']['mac_units']}",
        f"#define {chip_name}_CLOCK_MHZ        {spec['compute_arch']['clock_mhz']}",
        "",
        "/* ================= Supported AI Operators ================= */",
    ]

    for op in spec["compute_arch"]["supported_ops"]:
        lines.append(f"#define {chip_name}_{op['name']:<22} {op['code']}")

    lines.extend(
        [
            "",
            "/* ================= BAR0 Register Offsets ================= */",
        ]
    )

    for reg in spec["registers"]:
        lines.append(
            f"#define {chip_name}_{reg['name']}_OFFSET  {reg['offset']}  "
            f"/* [{reg['access']}] {_c_comment(reg['desc'])} */"
        )

    lines.extend(
        [
            "",
            "/* ================= Register Default Values ================= */",
        ]
    )

    for reg in spec["registers"]:
        lines.append(f"#define {chip_name}_{reg['name']}_DEF  {reg['default']}")

    lines.extend(
        [
            "",
            "/* ================= Control & Status Bitmasks ================= */",
        ]
    )

    for bit_name, bit_val in _bitfields_items(spec):
        lines.append(f"#define {chip_name}_{bit_name}_BITMASK  {bit_val}")

    if schema.is_v3(spec):
        lines.extend(_v3_header_lines(spec, chip_name))

    lines.extend(_model_abi_header_lines(spec, chip_name))

    lines.extend(["", f"#endif /* {guard} */", ""])
    return "\n".join(lines)


def _model_abi_header_lines(spec: dict, chip_name: str) -> list[str]:
    prefix = chip_name.lower()
    lines = [
        "",
        "/* ================= Model Hook ABI (Plain C) ================= */",
        f"typedef struct {prefix}_dev {prefix}_dev_t;",
        "",
        "typedef struct {",
        "    uint8_t *data;",
        "    size_t size;",
        f"}} {prefix}_bar2_span_t;",
        "",
        f"typedef uint32_t (*{prefix}_reg_read_fn)({prefix}_dev_t *dev, uint32_t current_val);",
        f"typedef void (*{prefix}_reg_write_fn)({prefix}_dev_t *dev, uint32_t val);",
        f"typedef void (*{prefix}_lifecycle_fn)({prefix}_dev_t *dev);",
        f"typedef void (*{prefix}_reset_fn)({prefix}_dev_t *dev, bool hard_reset);",
        "",
        "typedef struct {",
        f"    {prefix}_lifecycle_fn on_realize;",
        f"    {prefix}_lifecycle_fn on_exit;",
        f"    {prefix}_reset_fn on_reset;",
        f"    {prefix}_lifecycle_fn on_complete;",
    ]
    for reg in spec["registers"]:
        reg_lower = reg["name"].lower()
        lines.append(f"    {prefix}_reg_read_fn on_{reg_lower}_read;")
        lines.append(f"    {prefix}_reg_write_fn on_{reg_lower}_write;")
    lines.extend([
        f"}} {prefix}_model_ops_t;",
        "",
        f"void {prefix}_register_model(const {prefix}_model_ops_t *ops);",
        "",
        f"uint32_t {prefix}_bar0_read({prefix}_dev_t *dev, uint32_t offset);",
        f"void {prefix}_bar0_write({prefix}_dev_t *dev, uint32_t offset, uint32_t val);",
        f"{prefix}_bar2_span_t {prefix}_bar2_span({prefix}_dev_t *dev);",
        f"void *{prefix}_get_model_data({prefix}_dev_t *dev);",
        f"void {prefix}_set_model_data({prefix}_dev_t *dev, void *data);",
        f"void {prefix}_schedule_complete({prefix}_dev_t *dev);",
        f"void {prefix}_finish({prefix}_dev_t *dev, bool err, uint32_t cycles);",
    ])
    return lines


def _v3_header_lines(spec: dict, chip_name: str) -> list[str]:
    submission = schema.submission_mode(spec)
    completion = schema.completion_mode(spec)
    lines = [
        "",
        "/* ================= Submission / Completion Model ================= */",
        f"#define {chip_name}_SUBMISSION_BAR2_DESCRIPTOR  "
        f"{int(submission == schema.SUBMISSION_DESCRIPTOR)}",
        f"#define {chip_name}_COMPLETION_MSI  "
        f"{int(completion == schema.COMPLETION_MSI)}",
    ]
    descriptor = schema.descriptor_info(spec)
    if descriptor is not None:
        reserved_offset, reserved_size = schema.bar2_reserved_range(spec)
        lines.extend([
            f"#define {chip_name}_DESC_MAGIC  0x{descriptor['magic']:08x}u",
            f"#define {chip_name}_DESC_VERSION  {descriptor['version']}u",
            f"#define {chip_name}_DESC_SIZE  {descriptor['size']}u",
            f"#define {chip_name}_DESC_BAR2_OFFSET  0x{descriptor['bar2_offset']:x}u",
            f"#define {chip_name}_DESC_OFFSET_REG  0x{descriptor['offset_reg']:x}u",
            f"#define {chip_name}_DESC_LENGTH_REG  0x{descriptor['length_reg']:x}u",
            f"#define {chip_name}_BAR2_RESERVED_OFFSET  0x{reserved_offset:x}u",
            f"#define {chip_name}_BAR2_RESERVED_SIZE  0x{reserved_size:x}u",
        ])
        for name, offset, _ in schema.DESCRIPTOR_LAYOUT:
            lines.append(f"#define {chip_name}_DESC_OFF_{name.upper()}  {offset}u")
    if completion == schema.COMPLETION_MSI:
        lines.append(f"#define {chip_name}_MSI_VECTORS  {schema.MSI_VECTORS}")
    return lines


def unsupported_qemu_features(spec: dict) -> list[str]:
    """Return any spec features the generated QEMU device does not implement."""
    return []


def _join_cases(macros: list[str], indent: str = "    ") -> str:
    return "\n".join(f"{indent}case {m}:" for m in macros)


def generate_vnpu_pci_c(spec: dict, header: str | None = None) -> str:
    spec = schema.normalize(spec)
    v = ChipView(spec, header)
    fn = v.fn
    st = v.state
    chip = v.chip
    abi = v.abi_prefix

    descriptor_mode = schema.submission_mode(spec) == schema.SUBMISSION_DESCRIPTOR
    msi_mode = schema.completion_mode(spec) == schema.COMPLETION_MSI
    async_mode = descriptor_mode or msi_mode
    has_irq_status = v.has("irq_status")

    ro_macros = []
    rw_regs = []
    rw1c_regs = []
    for reg in spec["registers"]:
        role = reg.get("role")
        macro = v.reg_off(reg)
        if role == "ctrl":
            continue
        if role in schema.RO_ROLES:
            ro_macros.append(macro)
        elif role in schema.RW_ROLES:
            rw_regs.append(reg)
        elif role in schema.RW1C_ROLES:
            rw1c_regs.append(reg)

    reset_lines = [
        "    memset(s->regs, 0, sizeof(s->regs));",
    ]
    for reg in spec["registers"]:
        reset_lines.append(
            f"    *{fn}_reg(s, {v.reg_off(reg)}) = {v.reg_def(reg)};"
        )

    finish_lines = [
        f"    {st} *s = dev->shell;",
        f'    uint32_t status = {v.bit("STAT_DONE")};',
    ]
    if has_irq_status:
        finish_lines.append(f'    uint32_t irq_bit = {v.bit("IRQ_DONE")};')
    finish_lines.append("    if (err) {")
    finish_lines.append(f'        status |= {v.bit("STAT_ERR")};')
    if has_irq_status:
        finish_lines.append(f'        irq_bit = {v.bit("IRQ_ERR")};')
    finish_lines.append("    }")
    if v.has("cycles"):
        finish_lines.append(f'    *{fn}_reg(s, {v.off("cycles")}) = cycles;')
    else:
        finish_lines.append("    (void)cycles;")
    finish_lines.append(f'    *{fn}_reg(s, {v.off("status")}) = status;')
    if has_irq_status:
        finish_lines.append(f'    *{fn}_reg(s, {v.off("irq_status")}) |= irq_bit;')
    if msi_mode:
        finish_lines.extend([
            f'    if ((*{fn}_reg(s, {v.off("ctrl")}) & {v.bit("CTRL_IRQ_EN")}) &&',
            "        msi_enabled(PCI_DEVICE(s))) {",
            "        msi_notify(PCI_DEVICE(s), 0);",
            "    }",
        ])
    finish_body = "\n".join(finish_lines)

    ctrl_reg = v.by_role["ctrl"]
    ctrl_hook = f"on_{ctrl_reg['name'].lower()}_write"
    ctrl_mask_parts = [v.bit("CTRL_START"), v.bit("CTRL_RESET")]
    if v.ctrl_has("CTRL_IRQ_EN"):
        ctrl_mask_parts.append(v.bit("CTRL_IRQ_EN"))
        store_ctrl = f"v & {v.bit('CTRL_IRQ_EN')}"
    else:
        store_ctrl = "0"
    ctrl_mask = (" |\n" + " " * 14).join(ctrl_mask_parts)

    ro_block = ""
    if ro_macros:
        ro_block = _join_cases(ro_macros) + "\n        return;\n"

    rw_blocks = []
    for reg in rw_regs:
        hook = f"on_{reg['name'].lower()}_write"
        rw_blocks.append(
            f"    case {v.reg_off(reg)}:\n"
            f"        *{fn}_reg(s, addr) = v;\n"
            f"        if ({abi}_model.{hook}) {{\n"
            f"            {abi}_model.{hook}(&s->dev, v);\n"
            f"        }}\n"
            f"        return;"
        )
    rw_store = ("\n".join(rw_blocks) + "\n") if rw_blocks else ""

    rw1c_blocks = []
    for reg in rw1c_regs:
        hook = f"on_{reg['name'].lower()}_write"
        rw1c_blocks.append(
            f"    case {v.reg_off(reg)}:\n"
            f"        *{fn}_reg(s, addr) &= ~v;\n"
            f"        if ({abi}_model.{hook}) {{\n"
            f"            {abi}_model.{hook}(&s->dev, v);\n"
            f"        }}\n"
            f"        return;"
        )
    rw1c_store = ("\n".join(rw1c_blocks) + "\n") if rw1c_blocks else ""

    read_blocks = []
    for reg in spec["registers"]:
        hook = f"on_{reg['name'].lower()}_read"
        read_blocks.append(
            f"    case {v.reg_off(reg)}:\n"
            f"        val = *{fn}_reg(s, addr);\n"
            f"        if ({abi}_model.{hook}) {{\n"
            f"            val = {abi}_model.{hook}(&s->dev, val);\n"
            f"        }}\n"
            f"        return val;"
        )
    read_cases = "\n".join(read_blocks)

    include_lines = [
        '#include "qemu/osdep.h"',
        '#include "qemu/log.h"',
        '#include "qemu/module.h"',
        '#include "qemu/units.h"',
    ]
    if async_mode:
        include_lines.append('#include "qemu/timer.h"')
    include_lines.extend([
        '#include "hw/pci/pci.h"',
        '#include "hw/pci/pci_device.h"',
    ])
    if msi_mode:
        include_lines.append('#include "hw/pci/msi.h"')
    include_lines.extend([
        '#include "hw/qdev-properties.h"',
        '#include "qapi/error.h"',
        f'#include "{v.header}"',
    ])
    includes = "\n".join(include_lines)

    struct_lines = [
        "    PCIDevice parent_obj;",
        "    MemoryRegion bar0;",
        "    MemoryRegion bar2;",
        f"    uint32_t regs[{chip}_BAR0_SIZE / 4];",
        f"    struct {abi}_dev dev;",
        "    void *model_data;",
    ]
    if async_mode:
        struct_lines.extend([
            "    QEMUTimer exec_timer;",
            "    uint64_t exec_delay_ns;",
            "    bool in_flight;",
        ])
    struct_body = "\n".join(struct_lines)

    cancel_helper = ""
    if async_mode:
        cancel_helper = f'''
static void {fn}_cancel_pending({st} *s)
{{
    timer_del(&s->exec_timer);
    s->in_flight = false;
}}
'''

    if async_mode:
        schedule_block = f'''static void {fn}_complete_cb(void *opaque)
{{
    {st} *s = opaque;

    if (!s->in_flight) {{
        return;
    }}
    s->in_flight = false;
    if ({abi}_model.on_complete) {{
        {abi}_model.on_complete(&s->dev);
    }}
}}

void {abi}_schedule_complete({abi}_dev_t *dev)
{{
    {st} *s = dev->shell;
    uint64_t delay_ns = s->exec_delay_ns ? s->exec_delay_ns : 1;

    *{fn}_reg(s, {v.off("status")}) = {v.bit("STAT_BUSY")};
    s->in_flight = true;
    timer_mod_ns(&s->exec_timer,
                 qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + delay_ns);
}}'''
    else:
        schedule_block = f'''void {abi}_schedule_complete({abi}_dev_t *dev)
{{
    {st} *s = dev->shell;

    *{fn}_reg(s, {v.off("status")}) = {v.bit("STAT_BUSY")};
    if ({abi}_model.on_complete) {{
        {abi}_model.on_complete(&s->dev);
    }}
}}'''

    ctrl_cancel = f"            {fn}_cancel_pending(s);\n" if async_mode else ""
    ctrl_case = f'''    case {v.off("ctrl")}:
        v &= ({ctrl_mask});
        if (v & {v.bit("CTRL_RESET")}) {{
{ctrl_cancel}            {fn}_reset_regs(s);
            if ({abi}_model.on_reset) {{
                {abi}_model.on_reset(&s->dev, false);
            }}
            return;
        }}
        if ((v & {v.bit("CTRL_START")}) &&
            (*{fn}_reg(s, {v.off("status")}) & {v.bit("STAT_BUSY")})) {{
            return;
        }}
        *{fn}_reg(s, {v.off("ctrl")}) = {store_ctrl};
        if ({abi}_model.{ctrl_hook}) {{
            {abi}_model.{ctrl_hook}(&s->dev, v);
        }}
        return;'''

    msi_realize = ""
    if msi_mode:
        msi_realize = f'''    if (msi_init(pci, 0, {chip}_MSI_VECTORS, true, false, errp)) {{
        return;
    }}
'''
    timer_realize = ""
    if async_mode:
        timer_realize = f'''
    s->in_flight = false;
    timer_init_ns(&s->exec_timer, QEMU_CLOCK_VIRTUAL,
                  {fn}_complete_cb, s);
'''

    exit_cancel = f"    {fn}_cancel_pending(s);\n" if async_mode else ""
    exit_msi = "\n    msi_uninit(pci);" if msi_mode else ""
    props_def = ""
    props_hook = ""
    reset_cancel = ""
    if async_mode:
        props_def = f'''
static Property {fn}_properties[] = {{
    DEFINE_PROP_UINT64("exec-delay-ns", {st}, exec_delay_ns, 100000),
    DEFINE_PROP_END_OF_LIST(),
}};
'''
        props_hook = f"\n    device_class_set_props(dc, {fn}_properties);"
        reset_cancel = f"    {fn}_cancel_pending(s);\n"

    text = f'''/* Auto-generated by QNX-vNPU-Gen. Do not edit.
 * Edit chips/<name>/spec.json and re-run tools/gen_vchip.py
 *
 * Generated QEMU PCI shell for {v.dev}. Behavioral models register hooks via
 * {v.header}.
 */

{includes}

#define {v.type_macro} "{v.dev}"
OBJECT_DECLARE_SIMPLE_TYPE({st}, {v.class_sym})

struct {abi}_dev {{
    {st} *shell;
}};

struct {st} {{
{struct_body}
}};

static {abi}_model_ops_t {abi}_model;

static uint32_t *{fn}_reg({st} *s, hwaddr offset)
{{
    return &s->regs[offset / 4];
}}

static bool {fn}_bar0_access_ok(hwaddr addr, unsigned size)
{{
    return size == 4 && (addr & 3) == 0;
}}
{cancel_helper}
static void {fn}_reset_regs({st} *s)
{{
{chr(10).join(reset_lines)}
}}

void {abi}_register_model(const {abi}_model_ops_t *ops)
{{
    if (ops) {{
        {abi}_model = *ops;
    }} else {{
        memset(&{abi}_model, 0, sizeof({abi}_model));
    }}
}}

uint32_t {abi}_bar0_read({abi}_dev_t *dev, uint32_t offset)
{{
    {st} *s = dev->shell;

    if ((offset & 3u) != 0 || offset >= {chip}_BAR0_SIZE) {{
        return 0xffffffffu;
    }}
    return *{fn}_reg(s, offset);
}}

void {abi}_bar0_write({abi}_dev_t *dev, uint32_t offset, uint32_t val)
{{
    {st} *s = dev->shell;

    if ((offset & 3u) != 0 || offset >= {chip}_BAR0_SIZE) {{
        return;
    }}
    *{fn}_reg(s, offset) = val;
}}

{abi}_bar2_span_t {abi}_bar2_span({abi}_dev_t *dev)
{{
    {st} *s = dev->shell;
    uint8_t *ptr = memory_region_get_ram_ptr(&s->bar2);
    {abi}_bar2_span_t span = {{
        .data = ptr,
        .size = ptr ? (size_t){chip}_BAR2_SIZE : 0,
    }};
    return span;
}}

void *{abi}_get_model_data({abi}_dev_t *dev)
{{
    return dev->shell->model_data;
}}

void {abi}_set_model_data({abi}_dev_t *dev, void *data)
{{
    dev->shell->model_data = data;
}}

void {abi}_finish({abi}_dev_t *dev, bool err, uint32_t cycles)
{{
{finish_body}
}}

{schedule_block}

static uint64_t {fn}_mmio_read(void *opaque, hwaddr addr, unsigned size)
{{
    {st} *s = opaque;
    uint32_t val;

    if (!{fn}_bar0_access_ok(addr, size)) {{
        return ~0ULL;
    }}
    switch (addr) {{
{read_cases}
    default:
        return 0xffffffffu;
    }}
}}

static void {fn}_mmio_write(void *opaque, hwaddr addr, uint64_t val,
                            unsigned size)
{{
    {st} *s = opaque;
    uint32_t v = (uint32_t)val;

    if (!{fn}_bar0_access_ok(addr, size)) {{
        return;
    }}

    switch (addr) {{
{ro_block}{ctrl_case}
{rw_store}{rw1c_store}    default:
        return;
    }}
}}

static const MemoryRegionOps {fn}_bar0_ops = {{
    .read = {fn}_mmio_read,
    .write = {fn}_mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {{
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    }},
    .impl = {{
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    }},
}};

static void {fn}_instance_init(Object *obj)
{{
    {st} *s = {v.class_sym}(obj);

    s->dev.shell = s;
}}

static void {fn}_realize(PCIDevice *pci, Error **errp)
{{
    {st} *s = {v.class_sym}(pci);

    s->dev.shell = s;
    {fn}_reset_regs(s);

    memory_region_init_io(&s->bar0, OBJECT(s), &{fn}_bar0_ops, s,
                          "{v.dev}-bar0", {chip}_BAR0_SIZE);
    pci_register_bar(pci, 0, PCI_BASE_ADDRESS_SPACE_MEMORY, &s->bar0);

    memory_region_init_ram(&s->bar2, OBJECT(s), "{v.dev}-bar2",
                           {chip}_BAR2_SIZE, errp);
    if (*errp) {{
        return;
    }}
{msi_realize}    pci_register_bar(pci, 2,
                     PCI_BASE_ADDRESS_SPACE_MEMORY |
                     PCI_BASE_ADDRESS_MEM_TYPE_64 |
                     PCI_BASE_ADDRESS_MEM_PREFETCH,
                     &s->bar2);
{timer_realize}
    pci->config[PCI_INTERRUPT_PIN] = 1;
    if ({abi}_model.on_realize) {{
        {abi}_model.on_realize(&s->dev);
    }}
}}

static void {fn}_exit(PCIDevice *pci)
{{
    {st} *s = {v.class_sym}(pci);

{exit_cancel}    if ({abi}_model.on_exit) {{
        {abi}_model.on_exit(&s->dev);
    }}{exit_msi}
}}

static void {fn}_reset(DeviceState *dev)
{{
    {st} *s = {v.class_sym}(dev);
    uint8_t *sram;

{reset_cancel}    {fn}_reset_regs(s);
    sram = memory_region_get_ram_ptr(&s->bar2);
    if (sram) {{
        memset(sram, 0, {chip}_BAR2_SIZE);
    }}
    if ({abi}_model.on_reset) {{
        {abi}_model.on_reset(&s->dev, true);
    }}
}}
{props_def}
static void {fn}_class_init(ObjectClass *klass, void *data)
{{
    DeviceClass *dc = DEVICE_CLASS(klass);
    PCIDeviceClass *k = PCI_DEVICE_CLASS(klass);

    (void)data;
    k->realize = {fn}_realize;
    k->exit = {fn}_exit;
    k->vendor_id = {chip}_VENDOR_ID;
    k->device_id = {chip}_DEVICE_ID;
    k->revision = {chip}_REVISION_ID;
    k->class_id = PCI_CLASS_PROCESSOR_CO;
    dc->desc = "{_c_string(v.desc)}";
    set_bit(DEVICE_CATEGORY_MISC, dc->categories);
    dc->reset = {fn}_reset;{props_hook}
}}

static const TypeInfo {fn}_info = {{
    .name = {v.type_macro},
    .parent = TYPE_PCI_DEVICE,
    .instance_size = sizeof({st}),
    .instance_init = {fn}_instance_init,
    .class_init = {fn}_class_init,
    .interfaces = (InterfaceInfo[]) {{
        {{ INTERFACE_CONVENTIONAL_PCI_DEVICE }},
        {{ }},
    }},
}};

static void {fn}_register_types(void)
{{
    type_register_static(&{fn}_info);
}}

type_init({fn}_register_types)
'''
    return text


def chip_stem(spec: dict, spec_path: Path | str | None = None) -> str:
    if spec_path is not None:
        return Path(spec_path).parent.name
    name = spec["chip_name"]
    if name.upper().startswith("VNPU_"):
        return name[5:].lower()
    return name.lower()


def qemu_c_name(stem: str) -> str:
    return f"vnpu_{stem}.c"


def hw_header_name(stem: str) -> str:
    return f"vnpu_{stem}_hw_defs.h"


def generate_qnx_devctl(spec: dict, guard: str = "VNPU_DEVCTL_H") -> str:
    spec = schema.normalize(spec)
    chip = spec["chip_name"]
    return f'''#ifndef {guard}
#define {guard}

#include "vnpu_dcmd.h"

/*
 * Auto-generated by QNX-vNPU-Gen for {chip}.
 * DCMD numbers are shared so a test binary can talk to any generated resmgr.
 */

#endif
'''


def _c_u32(value: int) -> str:
    return f"0x{value:x}u"


def _render_step(step: dict) -> str:
    op = step["op"]
    if op == "write_arg":
        aux = ARG_C[step["aux"]]
    elif op == "read_result":
        aux = RESULT_C[step["aux"]]
    else:
        aux = "0"
    return (
        "    { "
        f"{STEP_C[op]}, {aux}, {_c_u32(step['reg_offset'])}, "
        f"{_c_u32(step['imm_or_opcode'])}, {_c_u32(step['bit_mask'])}, "
        f"{int(step['max_iterations'])}u "
        "},"
    )


def _render_step_array(name: str, steps: list[dict]) -> str:
    body = "\n".join(_render_step(step) for step in steps)
    return f"static const vnpu_step_t {name}[] = {{\n{body}\n}};\n"


def render_backend(stem: str, compiled: dict) -> tuple[str, str]:
    """Return (header, source) for one chip's resolved recipe backend."""
    if not schema.is_ascii_c_identifier(stem):
        raise schema.SpecError([
            f"chip directory {stem!r} is not an ASCII C identifier"
        ])
    backend_id = compiled["backend_id"]
    if re.fullmatch(r"[0-9a-f]{64}", backend_id) is None:
        raise schema.SpecError([
            "combined backend id is not 64 lowercase hex characters"
        ])
    guard = f"{stem.upper()}_BACKEND_H"
    header = (
        "/* Auto-generated by QNX-vNPU-Gen. Do not edit. */\n"
        f"#ifndef {guard}\n"
        f"#define {guard}\n"
        "\n"
        "#include \"vnpu_backend.h\"\n"
        "\n"
        "extern const vnpu_backend_t vnpu_backend;\n"
        "\n"
        f"#endif /* {guard} */\n"
    )
    chunks: list[str] = [
        "/* Auto-generated by QNX-vNPU-Gen. Do not edit. */",
        "/* Resolved chip descriptor and recipe steps. No Resource Manager code. */",
        f"#include \"{stem}_backend.h\"",
        "",
        "/* op, aux, reg_offset, imm_or_opcode, bit_mask, max_iterations */",
        "",
    ]

    def array_ref(name: str, steps: list[dict]) -> tuple[str, str]:
        if not steps:
            return "NULL", "0u"
        chunks.append(_render_step_array(name, steps))
        return name, f"{len(steps)}u"

    probe_ref, probe_count = array_ref(f"{stem}_probe_steps", compiled["probe"])
    init_ref, init_count = array_ref(f"{stem}_init_steps", compiled["init"])
    reset_ref, reset_count = array_ref(f"{stem}_reset_steps", compiled["reset"])
    shutdown_ref, shutdown_count = array_ref(
        f"{stem}_shutdown_steps", compiled["shutdown"]
    )
    rows: list[str] = []
    for operation in compiled["operations"]:
        symbol = LOGICAL_SYMBOL[operation["logical_op"]]
        array_name = f"{stem}_{symbol}_steps"
        chunks.append(_render_step_array(array_name, operation["steps"]))
        rows.append(
            "    { "
            f"{LOGICAL_C[operation['logical_op']]}, "
            f"{_c_u32(operation['hw_opcode'])}, "
            f"{len(operation['steps'])}u, {array_name} "
            "},"
        )
    chunks.append(
        f"static const vnpu_op_recipe_t {stem}_ops[] = {{\n"
        + "\n".join(rows)
        + "\n};\n"
    )
    fields = [
        f".log_name = \"{_c_string(compiled['log_name'])}\"",
        f".device_node = \"{_c_string(compiled['device_node'])}\"",
        f".vendor_id = {_c_u32(compiled['vendor_id'])}",
        f".device_id = {_c_u32(compiled['device_id'])}",
        f".bar0_min = {_c_u32(compiled['bar0_min'])}",
        f".backend_id = \"{backend_id}\"",
        f".probe_steps = {probe_ref}",
        f".probe_count = {probe_count}",
        f".init_steps = {init_ref}",
        f".init_count = {init_count}",
        f".reset_steps = {reset_ref}",
        f".reset_count = {reset_count}",
        f".shutdown_steps = {shutdown_ref}",
        f".shutdown_count = {shutdown_count}",
        f".ops = {stem}_ops",
        f".op_count = {len(compiled['operations'])}u",
    ]
    fields.extend(_async_backend_fields(compiled))
    chunks.append(
        "const vnpu_backend_t vnpu_backend = {\n"
        + ",\n".join(f"    {field}" for field in fields)
        + "\n};\n"
    )
    return header, "\n".join(chunks)


def _async_backend_fields(compiled: dict) -> list[str]:
    """Only non-default model fields, so schema 2.0 backends stay byte-identical."""
    fields: list[str] = []
    submission = compiled.get("submission", schema.SUBMISSION_MMIO)
    completion = compiled.get("completion", schema.COMPLETION_POLL)
    descriptor = compiled.get("descriptor")
    reserved = compiled.get("bar2_reserved") or {"offset": 0, "size": 0}
    irq = compiled.get("irq")
    if submission != schema.SUBMISSION_MMIO:
        fields.append(f".submission = {SUBMISSION_C[submission]}")
    if descriptor is not None:
        fields.append(
            ".descriptor = { "
            f".magic = {_c_u32(descriptor['magic'])}, "
            f".version = {_c_u32(descriptor['version'])}, "
            f".size = {_c_u32(descriptor['size'])}, "
            f".bar2_offset = {_c_u32(descriptor['bar2_offset'])}, "
            f".offset_reg = {_c_u32(descriptor['offset_reg'])}, "
            f".length_reg = {_c_u32(descriptor['length_reg'])} }}"
        )
    if reserved["size"]:
        fields.append(f".bar2_reserved_offset = {_c_u32(reserved['offset'])}")
        fields.append(f".bar2_reserved_size = {_c_u32(reserved['size'])}")
    if completion != schema.COMPLETION_POLL:
        fields.append(f".completion = {COMPLETION_C[completion]}")
    if irq is not None:
        fields.append(
            ".irq = { "
            f".vector_count = {irq['vector_count']}u, "
            f".status_offset = {_c_u32(irq['status_offset'])}, "
            f".done_mask = {_c_u32(irq['done_mask'])}, "
            f".err_mask = {_c_u32(irq['err_mask'])} }}"
        )
    return fields


def write_qnx_drivers(
    spec: dict,
    compiled: dict,
    spec_path: Path | str | None = None,
    check: bool = False,
    stale: list[str] | None = None,
    obsolete: list[Path] | None = None,
) -> list[Path]:
    stem = chip_stem(spec, spec_path)
    gen_dir = ROOT / "qnx" / "driver" / "generated"
    header, source = render_backend(stem, compiled)
    guard = f"{spec['chip_name'].upper()}_DEVCTL_H"
    devctl = generate_qnx_devctl(spec, guard)
    outputs = [
        gen_dir / f"{stem}_backend.h",
        gen_dir / f"{stem}_backend.c",
        gen_dir / f"{stem}_devctl.h",
    ]
    write_text(str(outputs[0]), header, check, stale)
    write_text(str(outputs[1]), source, check, stale)
    write_text(str(outputs[2]), devctl, check, stale)
    if obsolete is not None:
        obsolete.append(gen_dir / f"{stem}_resmgr.c")
    if spec.get("qemu_device_name", "vnpu-pci") == "vnpu-pci":
        devctl_out = ROOT / "qnx" / "driver" / "vnpu_devctl.h"
        outputs.append(devctl_out)
        write_text(str(devctl_out), devctl, check, stale)
        if obsolete is not None:
            obsolete.append(ROOT / "qnx" / "driver" / "vnpu_resmgr.c")
    return outputs





def write_text(
    path: str,
    contents: str,
    check: bool = False,
    stale: list[str] | None = None,
) -> None:
    target = Path(path)
    if check:
        try:
            current = target.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != contents and stale is not None:
            stale.append(_relative_display(target))
        return
    try:
        # Leave identical files alone so build tools do not see a new mtime.
        if target.read_text(encoding="utf-8") == contents:
            return
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(contents)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


QEMU_DEVICE_DIR = ROOT / "qemu" / "device"
QEMU_GENERATED_DIR = QEMU_DEVICE_DIR / "generated"
QEMU_MODELS_DIR = QEMU_DEVICE_DIR / "models"


def default_outputs(spec_path: Path, spec: dict) -> tuple[str, str]:
    """(qemu C, hw header) named from the chip directory, not the QEMU type."""
    stem = chip_stem(spec, spec_path)
    return (
        str(QEMU_GENERATED_DIR / qemu_c_name(stem)),
        str(QEMU_GENERATED_DIR / hw_header_name(stem)),
    )


def _is_repo_chip(spec_path: Path | str | None) -> bool:
    if spec_path is None:
        return False
    try:
        rel = Path(spec_path).resolve().relative_to(ROOT / "chips")
    except ValueError:
        return False
    return len(rel.parts) == 2


def known_obsolete_outputs(spec: dict, spec_path: Path | str | None) -> list[Path]:
    """Exact pre-canonical paths this chip used to own. Never a glob.

    Only chips living under chips/<stem>/ own repo paths; temporary specs
    elsewhere must not delete anything in the repository.
    """
    if not _is_repo_chip(spec_path):
        return []
    chip_dir = Path(spec_path).resolve().parent
    dev = spec.get("qemu_device_name", "vnpu-pci")
    fn = dev.replace("-", "_")
    legacy_header = "hw_defs.h" if dev == "vnpu-pci" else f"{fn}_hw_defs.h"
    return [
        chip_dir / "generated" / "hw_defs.h",
        chip_dir / "generated" / "drv_defs.h",
        QEMU_DEVICE_DIR / f"{fn}.c",
        QEMU_DEVICE_DIR / legacy_header,
    ]


def resolve_recipe_path(spec_path: Path, recipe_arg: str | None) -> Path:
    if recipe_arg:
        return Path(recipe_arg)
    return spec_path.parent / "recipe.json"


def _relative_display(path: Path) -> str:
    """Repo-relative when the path lives here. Never an absolute path."""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def collect_inputs(
    spec_path: Path, recipe_path: Path
) -> tuple[dict | None, dict | None, list[str], list[str]]:
    spec_errors: list[str] = []
    recipe_errors: list[str] = []
    spec = None
    document = None
    try:
        spec = schema.normalize(schema.load_raw(spec_path))
        spec_errors.extend(schema.validate(spec))
    except schema.SpecError as exc:
        spec_errors.extend(exc.errors)
    except json.JSONDecodeError as exc:
        spec_errors.append(f"JSON decode error: {exc}")
    except OSError as exc:
        spec_errors.append(str(exc))

    try:
        document = recipe.load_raw(recipe_path)
    except recipe.RecipeError as exc:
        recipe_errors.extend(exc.errors)
        document = None
    except json.JSONDecodeError as exc:
        recipe_errors.append(f"JSON decode error: {exc}")
    except OSError as exc:
        recipe_errors.append(str(exc))
    else:
        recipe_errors.extend(recipe.validate_document(document))
        if spec is not None and not spec_errors:
            recipe_errors.extend(recipe.cross_validate(spec, document))

    if spec_errors:
        spec = None
    if recipe_errors:
        document = None
    return spec, document, spec_errors, recipe_errors


def report_input_errors(
    spec_path: Path,
    recipe_path: Path,
    spec_errors: list[str],
    recipe_errors: list[str],
) -> None:
    if spec_errors:
        print(schema.format_errors(spec_errors, str(spec_path)), file=sys.stderr)
    if recipe_errors:
        print(schema.format_errors(recipe_errors, str(recipe_path)), file=sys.stderr)


def generate_into(
    spec: dict,
    recipe_doc: dict,
    qemu_c_out: str,
    header_out: str | None = None,
    spec_path: Path | str | None = None,
    recipe_path: Path | str | None = None,
    check: bool = False,
    obsolete_found: list[str] | None = None,
) -> list[str]:
    stem = chip_stem(spec, spec_path)
    if not schema.is_ascii_c_identifier(stem):
        raise schema.SpecError([
            f"chip directory {stem!r} is not an ASCII C identifier"
        ])
    compiled = recipe.compile_backend(spec, recipe_doc)
    stale: list[str] = []
    if header_out is None:
        header_out = str(Path(qemu_c_out).with_name(hw_header_name(stem)))
    hw = generate_header(spec)
    pci_c = generate_vnpu_pci_c(spec, Path(header_out).name)

    obsolete = known_obsolete_outputs(spec, spec_path)
    write_text(header_out, hw, check, stale)
    write_text(qemu_c_out, pci_c, check, stale)
    driver_outputs = write_qnx_drivers(
        spec, compiled, spec_path, check, stale, obsolete
    )

    spec_file = Path(spec_path) if spec_path is not None else Path("spec.json")
    recipe_file = (
        Path(recipe_path) if recipe_path is not None else spec_file.parent / "recipe.json"
    )
    manifest_path = spec_file.parent / "generated" / "manifest.json"
    outputs = [Path(qemu_c_out), Path(header_out)]
    outputs.extend(driver_outputs)

    def display_path(path: Path) -> str:
        return _relative_display(path)

    manifest = {
        "schema_version": spec["schema_version"],
        "recipe_schema_version": recipe_doc["schema_version"],
        "generator_version": GENERATOR_VERSION,
        "hardware_contract_id": schema.contract_id(spec),
        "recipe_profile_id": recipe.profile_id(recipe_doc),
        "combined_backend_id": compiled["backend_id"],
        "source_spec": _relative_display(spec_file),
        "source_recipe": _relative_display(recipe_file),
        "device": {
            "chip_name": spec["chip_name"],
            "qemu_device_name": spec["qemu_device_name"],
            "device_node": recipe_doc["device_node"],
            "vendor_id": spec["pcie"]["vendor_id"],
            "device_id": spec["pcie"]["device_id"],
        },
        "generated_outputs": sorted(
            display_path(path) for path in outputs + [manifest_path]
        ),
    }
    write_text(
        str(manifest_path),
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        check,
        stale,
    )

    current = {path.resolve() for path in outputs + [manifest_path]}
    for path in obsolete:
        if path.resolve() in current or not path.is_file():
            continue
        if check:
            if obsolete_found is not None:
                obsolete_found.append(_relative_display(path))
        else:
            path.unlink()
            print(f"[SUCCESS] Removed obsolete {_relative_display(path)}")

    if not check:
        print(
            f"[SUCCESS] Generated {len(outputs) + 1} artifacts for "
            f"{spec['chip_name']} backend {compiled['backend_id'][:12]}"
        )
    return stale


def cmd_validate(args) -> int:
    spec_path = Path(args.spec)
    recipe_path = resolve_recipe_path(spec_path, args.recipe)
    spec, document, spec_errors, recipe_errors = collect_inputs(spec_path, recipe_path)
    report_input_errors(spec_path, recipe_path, spec_errors, recipe_errors)
    if spec is None or document is None:
        return 1
    print(
        f"[OK] {spec_path} ({spec['chip_name']}, "
        f"-device {spec.get('qemu_device_name', 'vnpu-pci')})"
    )
    print(
        f"[OK] {recipe_path} ({document['profile_name']}, "
        f"{len(document['operations'])} logical ops)"
    )
    return 0


def cmd_generate(args) -> int:
    spec_path = Path(args.spec)
    recipe_path = resolve_recipe_path(spec_path, args.recipe)
    spec, document, spec_errors, recipe_errors = collect_inputs(spec_path, recipe_path)
    report_input_errors(spec_path, recipe_path, spec_errors, recipe_errors)
    if spec is None or document is None:
        return 1
    return run_generate(
        spec, document, spec_path, recipe_path,
        args.qemu_c_out, args.header_out, args.check,
    )


def run_generate(
    spec: dict,
    document: dict,
    spec_path: Path,
    recipe_path: Path,
    qemu_c_out: str | None,
    header_out: str | None,
    check: bool,
) -> int:
    qemu_c, default_header = default_outputs(spec_path, spec)
    if qemu_c_out:
        qemu_c = qemu_c_out
        default_header = None
    if header_out:
        default_header = header_out
    obsolete: list[str] = []
    try:
        stale = generate_into(
            spec,
            document,
            qemu_c,
            default_header,
            spec_path,
            recipe_path,
            check,
            obsolete,
        )
    except schema.SpecError as exc:
        print(schema.format_errors(exc.errors, str(spec_path)), file=sys.stderr)
        return 1
    failed = False
    if stale:
        print("[STALE] generated outputs differ:", file=sys.stderr)
        for path in sorted(set(stale)):
            print(f"  {path}", file=sys.stderr)
        failed = True
    if obsolete:
        print(
            "[OBSOLETE] superseded generated outputs still present "
            "(run generate without --check to remove):",
            file=sys.stderr,
        )
        for path in sorted(set(obsolete)):
            print(f"  {path}", file=sys.stderr)
        failed = True
    if failed:
        return 1
    if check:
        print(f"[OK] generated outputs are current for {spec_path}")
    return 0


def _meson_block(c_files: list[str]) -> str:
    lines = [MARKER_BEGIN]
    for name in c_files:
        lines.append(
            f"system_ss.add(when: 'CONFIG_PCI', if_true: files('{name}'))"
        )
    lines.append(MARKER_END)
    return "\n".join(lines) + "\n"


def _meson_block_files(text: str) -> set[str]:
    match = re.search(
        re.escape(MARKER_BEGIN) + r"(.*?)" + re.escape(MARKER_END), text, flags=re.S
    )
    if match is None:
        return set()
    return set(re.findall(r"files\('([^'/]+)'\)", match.group(1)))


def collect_qemu_sources() -> tuple[dict[str, Path], list[str]]:
    """Map install basename -> source for generated devices and handwritten models.

    QEMU receives a flat hw/misc copy, so two sources with one basename are
    an error rather than a silent overwrite.
    """
    found: list[Path] = []
    for base in (QEMU_GENERATED_DIR, QEMU_MODELS_DIR):
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if (
                path.is_file()
                and path.suffix in (".c", ".h")
                and not path.name.startswith(".")
            ):
                found.append(path)
    sources: dict[str, Path] = {}
    errors: list[str] = []
    for path in sorted(found, key=lambda p: p.relative_to(ROOT).as_posix()):
        other = sources.get(path.name)
        if other is not None:
            errors.append(
                f"basename conflict for QEMU install: "
                f"{_relative_display(other)} and {_relative_display(path)}"
            )
            continue
        sources[path.name] = path
    return sources, errors


def cmd_install_qemu(args) -> int:
    qemu_dir = Path(args.qemu_dir).resolve()
    misc = qemu_dir / "hw" / "misc"
    meson = misc / "meson.build"
    if not meson.is_file():
        print(f"[ERROR] {meson} not found", file=sys.stderr)
        return 1

    if not args.no_generate:
        chips = sorted((ROOT / "chips").glob("*/spec.json"))
        if not chips:
            print("[ERROR] no chips/*/spec.json to generate", file=sys.stderr)
            return 1
        for spec_path in chips:
            recipe_path = spec_path.parent / "recipe.json"
            spec, document, spec_errors, recipe_errors = collect_inputs(
                spec_path, recipe_path
            )
            report_input_errors(spec_path, recipe_path, spec_errors, recipe_errors)
            if spec is None or document is None:
                return 1
            qemu_c, header = default_outputs(spec_path, spec)
            try:
                generate_into(
                    spec, document, qemu_c, header, spec_path, recipe_path
                )
            except schema.SpecError as exc:
                print(schema.format_errors(exc.errors, str(spec_path)), file=sys.stderr)
                return 1

    sources, errors = collect_qemu_sources()
    if errors:
        for error in errors:
            print(f"[ERROR] {error}", file=sys.stderr)
        return 1
    c_files = sorted(name for name in sources if name.endswith(".c"))
    if not c_files:
        print(
            f"[ERROR] no .c in {_relative_display(QEMU_GENERATED_DIR)} "
            f"or {_relative_display(QEMU_MODELS_DIR)}",
            file=sys.stderr,
        )
        return 1

    text = meson.read_text(encoding="utf-8")
    original_meson = text
    previous = _meson_block_files(text)
    for name in sorted((set(LEGACY_QEMU_INSTALLS) | previous) - set(sources)):
        stale_dst = misc / name
        if stale_dst.is_file():
            stale_dst.unlink()
            print(f"[SUCCESS] Removed obsolete {stale_dst}")

    for name in sorted(sources):
        dst = misc / name
        if dst.is_file() and dst.read_bytes() == sources[name].read_bytes():
            print(f"[OK] Unchanged {dst}")
            continue
        shutil.copy2(sources[name], dst)
        print(f"[SUCCESS] Installed {dst}")

    if EDU_HIJACK in text:
        text = text.replace(EDU_HIJACK, EDU_STOCK)
        text = text.replace(
            "#system_ss.add(when: 'CONFIG_EDU', if_true: files('edu.c'))\n",
            "",
        )
        print("[SUCCESS] Restored CONFIG_EDU -> edu.c")

    block = _meson_block(c_files)
    if MARKER_BEGIN in text:
        text = re.sub(
            re.escape(MARKER_BEGIN) + r".*?" + re.escape(MARKER_END) + r"\n?",
            block,
            text,
            count=1,
            flags=re.S,
        )
    else:
        text = text.rstrip() + "\n\n" + block
    if text != original_meson:
        meson.write_text(text, encoding="utf-8")
        print(f"[SUCCESS] Updated {meson}")
    else:
        print(f"[OK] Unchanged {meson}")
    for name in c_files:
        print(f"         CONFIG_PCI += {name}")
    print(f"Rebuild with: ninja -C {qemu_dir / 'build'} qemu-system-x86_64")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate the QEMU device, hardware header, and QNX backend."
    )
    sub = parser.add_subparsers(dest="cmd")

    p_val = sub.add_parser(
        "validate", help="Validate a hardware spec and its recipe profile"
    )
    p_val.add_argument("--spec", required=True, help="Path to JSON chip specification")
    p_val.add_argument(
        "--recipe",
        default=None,
        help="Recipe profile JSON (default: recipe.json beside the spec)",
    )

    p_gen = sub.add_parser("generate", help="Emit headers, QEMU device, and QNX backend")
    p_gen.add_argument("--spec", default="chips/h20_lite/spec.json")
    p_gen.add_argument(
        "--recipe",
        default=None,
        help="Recipe profile JSON (default: recipe.json beside the spec)",
    )
    _add_output_overrides(p_gen)
    p_gen.add_argument(
        "--check",
        action="store_true",
        help="Check generated outputs without writing them",
    )

    p_ins = sub.add_parser(
        "install-qemu",
        help="Copy generated device sources into a QEMU tree and patch meson.build",
    )
    p_ins.add_argument(
        "--qemu-dir",
        default=str(ROOT.parent / "qemu-8.2.2"),
        help="QEMU source tree (contains hw/misc/meson.build)",
    )
    p_ins.add_argument(
        "--no-generate",
        action="store_true",
        help="Only copy existing qemu/device/generated and models files; do not regenerate",
    )
    return parser


def _add_output_overrides(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--qemu-c-out",
        default=None,
        help="QEMU device source (default: qemu/device/generated/vnpu_<chip>.c)",
    )
    parser.add_argument(
        "--header-out",
        default=None,
        help="Hardware header (default: vnpu_<chip>_hw_defs.h beside the QEMU source)",
    )


def legacy_generate(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the QEMU device, hardware header, and QNX backend."
    )
    parser.add_argument(
        "--spec",
        default="chips/h20_lite/spec.json",
        help="Path to JSON chip specification",
    )
    _add_output_overrides(parser)
    parser.add_argument(
        "--recipe",
        default=None,
        help="Recipe profile JSON (default: recipe.json beside the spec)",
    )
    args = parser.parse_args(argv)
    spec_path = Path(args.spec)
    recipe_path = resolve_recipe_path(spec_path, args.recipe)
    spec, document, spec_errors, recipe_errors = collect_inputs(spec_path, recipe_path)
    report_input_errors(spec_path, recipe_path, spec_errors, recipe_errors)
    if spec is None or document is None:
        return 1
    return run_generate(
        spec, document, spec_path, recipe_path,
        args.qemu_c_out, args.header_out, False,
    )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("validate", "generate", "install-qemu"):
        args = build_parser().parse_args(argv)
        if args.cmd == "validate":
            return cmd_validate(args)
        if args.cmd == "generate":
            return cmd_generate(args)
        if args.cmd == "install-qemu":
            return cmd_install_qemu(args)
        return 2
    return legacy_generate(argv)


if __name__ == "__main__":
    sys.exit(main())
