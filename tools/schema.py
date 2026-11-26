#!/usr/bin/env python3
"""Schema v2/v3: load, normalize, and validate chip JSON specs.

Hardware specs own PCI/BAR/register/bit/opcode/kernel facts. Logical API
mapping lives in the sibling recipe profile (see tools/recipe.py).

Schema 2.0 is the MMIO-doorbell profile: operands are written to BAR0
registers and completion is polled. Schema 3.0 adds two orthogonal axes:

* ``submission.mode``: ``mmio_registers`` (2.0 behavior) or
  ``bar2_descriptor`` (one fixed 32-byte little-endian descriptor in the
  reserved top 4 KiB of BAR2; before the doorbell the driver writes its
  BAR2 offset to the ``desc_offset`` register and the fixed 32-byte length
  to the ``desc_length`` register).
* ``completion.mode``: ``poll`` (2.0 behavior) or ``msi`` (one MSI vector,
  RW1C ``irq_status`` register with IRQ_DONE/IRQ_ERR bits).

A 2.0 spec is interpreted as ``mmio_registers`` + ``poll``.
"""

from __future__ import annotations

import json
import hashlib
import re
import struct
from copy import deepcopy
from pathlib import Path
from typing import Any

SPEC_V2 = "2.0"
SPEC_V3 = "3.0"
SPEC_VERSIONS = (SPEC_V2, SPEC_V3)

SUBMISSION_MMIO = "mmio_registers"
SUBMISSION_DESCRIPTOR = "bar2_descriptor"
SUBMISSION_MODES = (SUBMISSION_MMIO, SUBMISSION_DESCRIPTOR)
COMPLETION_POLL = "poll"
COMPLETION_MSI = "msi"
COMPLETION_MODES = (COMPLETION_POLL, COMPLETION_MSI)

# Fixed little-endian descriptor wire format: (field, byte offset, byte width).
DESCRIPTOR_LAYOUT = (
    ("magic", 0, 4),
    ("version", 4, 2),
    ("size", 6, 2),
    ("opcode", 8, 4),
    ("src_a", 12, 4),
    ("src_b", 16, 4),
    ("dst", 20, 4),
    ("len", 24, 4),
    ("flags", 28, 4),
)
DESCRIPTOR_STRUCT = struct.Struct("<IHHIIIIII")
DESCRIPTOR_SIZE = DESCRIPTOR_STRUCT.size
BAR2_RESERVED_BYTES = 4096
MSI_VECTORS = 1

ROLES_REQUIRED = ("id", "ctrl", "status", "opcode", "src_a", "dst", "len")
ROLES_OPTIONAL_SINGLE = ("info", "src_b", "cycles")
ROLES_MULTI = ("gp_rw", "gp_ro")
DESCRIPTOR_ROLES = ("desc_offset", "desc_length")
ROLES_V3_SINGLE = DESCRIPTOR_ROLES + ("irq_status",)
ROLES_OPERANDS = ("opcode", "src_a", "src_b", "dst", "len")
ROLES_ALL = frozenset(
    ROLES_REQUIRED + ROLES_OPTIONAL_SINGLE + ROLES_MULTI + ROLES_V3_SINGLE
)
ROLES_SINGLE = frozenset(ROLES_REQUIRED + ROLES_OPTIONAL_SINGLE + ROLES_V3_SINGLE)

KERNELS_BUILTIN = frozenset({"nop", "int8_dot", "int8_relu", "int8_matmul_4x4"})
KERNELS_NEED_SRC_B = frozenset({"int8_dot", "int8_matmul_4x4"})

CTRL_BITS_REQUIRED = ("CTRL_START", "CTRL_RESET")
CTRL_BITS_OPTIONAL = ("CTRL_IRQ_EN",)
STATUS_BITS_REQUIRED = ("STAT_BUSY", "STAT_DONE", "STAT_ERR")
IRQ_BITS_REQUIRED = ("IRQ_DONE", "IRQ_ERR")
BIT_ROLES = frozenset({"ctrl", "status", "irq_status"})

ROLE_BY_NAME = {
    "REG_DEV_ID": "id",
    "REG_ARCH_INFO": "info",
    "REG_CTRL": "ctrl",
    "REG_STATUS": "status",
    "REG_OP_TYPE": "opcode",
    "REG_SRC_A_OFF": "src_a",
    "REG_SRC_B_OFF": "src_b",
    "REG_DST_OFF": "dst",
    "REG_VEC_LEN": "len",
    "REG_EXEC_CYCLES": "cycles",
}

# Unlisted op names default to unimplemented (header macro only).
KERNEL_BY_OP_NAME = {
    "OP_NOP": "nop",
    "OP_INT8_DOT_PRODUCT": "int8_dot",
}

# Stable logical API vocabulary. Hardware specs do not own this mapping;
# recipe profiles bind these names to hardware operations.
LOGICAL_OPS = frozenset({"NOP", "INT8_DOT", "RELU", "MATMUL_4X4"})
KERNEL_BY_LOGICAL = {
    "NOP": "nop",
    "INT8_DOT": "int8_dot",
    "RELU": "int8_relu",
    "MATMUL_4X4": "int8_matmul_4x4",
}

ROOT_FIELDS = frozenset({
    "schema_version", "chip_name", "qemu_device_name", "device_node",
    "description", "pcie", "compute_arch", "registers", "bitfields",
})
ROOT_FIELDS_V3 = ROOT_FIELDS | {"submission", "completion"}
PCIE_FIELDS = frozenset({
    "vendor_id", "device_id", "revision_id", "bar0_mmio_size_bytes",
    "bar2_vram_size_mb", "msi",
})
MSI_FIELDS = frozenset({"enabled", "vectors"})
COMPUTE_FIELDS = frozenset({"mac_units", "clock_mhz", "supported_ops"})
OP_FIELDS = frozenset({"name", "code", "kernel"})
REGISTER_FIELDS = frozenset({
    "name", "offset", "access", "default", "role", "desc", "bits",
})
SUBMISSION_FIELDS = frozenset({"mode", "descriptor"})
DESCRIPTOR_FIELDS = frozenset({"magic", "version"})
COMPLETION_FIELDS = frozenset({"mode"})

RO_ROLES = frozenset({"id", "info", "status", "cycles", "gp_ro"})
RW_ROLES = frozenset({
    "ctrl", "opcode", "src_a", "src_b", "dst", "len", "gp_rw", "desc_offset",
    "desc_length",
})
RW1C_ROLES = frozenset({"irq_status"})
ACCESS_V2 = ("RO", "RW")
ACCESS_V3 = ("RO", "RW", "RW1C")

BAR0_MIN = 256
BAR0_MAX = 1024 * 1024
BAR2_MB_MIN = 1
BAR2_MB_MAX = 256
UINT32_MAX = 0xFFFFFFFF

ASCII_C_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$", re.ASCII)
QEMU_DEVICE_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", re.ASCII)
DEVICE_NODE_RE = re.compile(r"^/dev/[A-Za-z0-9._+\-]+$", re.ASCII)
INTEGER_LITERAL_RE = re.compile(
    r"^-?(?:0[xX][0-9A-Fa-f]+|0|[1-9][0-9]*)$", re.ASCII
)


def is_ascii_c_identifier(value: Any) -> bool:
    return isinstance(value, str) and ASCII_C_IDENTIFIER_RE.fullmatch(value) is not None


def is_safe_device_node(value: Any) -> bool:
    """One /dev component. Dots are allowed; '..' is not a safe node."""
    return (
        isinstance(value, str)
        and DEVICE_NODE_RE.fullmatch(value) is not None
        and ".." not in value
    )


class SpecError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__(format_errors(self.errors))


def format_errors(errors: list[str], path: str | None = None) -> str:
    prefix = f"[ERROR] {path}:\n" if path else "invalid chip spec:\n"
    if len(errors) == 1 and path is None:
        return errors[0]
    body = "\n".join(f"  - {e}" for e in errors)
    return prefix + body if path else body.lstrip()


def parse_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise SpecError([f"{field}: boolean is not an integer"])
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        if INTEGER_LITERAL_RE.fullmatch(value) is None:
            raise SpecError([f"{field}: invalid ASCII integer literal {value!r}"])
        try:
            signless = value[1:] if value.startswith("-") else value
            base = 16 if signless.lower().startswith("0x") else 10
            return int(value, base)
        except ValueError as exc:
            raise SpecError([f"{field}: cannot parse integer {value!r}"]) from exc
    raise SpecError([f"{field}: expected int or hex string, got {type(value).__name__}"])


def is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def bitmask_hex(bit: int) -> str:
    val = 1 << bit
    return f"0x{val:02x}" if val <= 0xFF else f"0x{val:x}"


def load_raw(path: str | Path) -> dict:
    with Path(path).open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise SpecError(["root: expected a JSON object"])
    return data


def _reg_where(index: int, reg: dict) -> str:
    name = reg.get("name")
    if isinstance(name, str) and name:
        return f"registers[{index}] ({name})"
    return f"registers[{index}]"


def _find_role(spec: dict, role: str) -> dict | None:
    for reg in spec.get("registers", []):
        if isinstance(reg, dict) and reg.get("role") == role:
            return reg
    return None


def _bit_position_from_mask(mask: int) -> int | None:
    if mask <= 0 or (mask & (mask - 1)) != 0:
        return None
    return mask.bit_length() - 1


def normalize(raw: dict) -> dict:
    """Fill Schema v2 defaults. Does not mutate *raw*. String fields stay strings."""
    spec = deepcopy(raw)
    spec.setdefault("qemu_device_name", "vnpu-pci")

    pcie = spec.get("pcie")
    if isinstance(pcie, dict):
        pcie.setdefault("msi", {"enabled": False, "vectors": 1})

    registers = spec.get("registers")
    if isinstance(registers, list):
        for reg in registers:
            if not isinstance(reg, dict):
                continue
            if "role" not in reg:
                inferred = ROLE_BY_NAME.get(reg.get("name", ""))
                if inferred:
                    reg["role"] = inferred
            if "bits" not in reg:
                reg["bits"] = {}

    bitfields = spec.get("bitfields")
    if isinstance(bitfields, dict):
        for bit_name, bit_val in bitfields.items():
            try:
                mask = parse_int(bit_val, f"bitfields.{bit_name}")
            except SpecError:
                continue
            pos = _bit_position_from_mask(mask)
            if pos is None:
                continue
            target_role = None
            if bit_name.startswith("CTRL_"):
                target_role = "ctrl"
            elif bit_name.startswith("STAT_"):
                target_role = "status"
            elif bit_name.startswith("IRQ_"):
                target_role = "irq_status"
            if target_role is None:
                continue
            host = _find_role(spec, target_role)
            if host is None:
                continue
            bits = host.setdefault("bits", {})
            if bit_name not in bits:
                bits[bit_name] = pos

    if not spec.get("bitfields"):
        synthesized: dict[str, str] = {}
        if isinstance(registers, list):
            for reg in registers:
                if not isinstance(reg, dict):
                    continue
                for bname, bpos in (reg.get("bits") or {}).items():
                    try:
                        synthesized[bname] = bitmask_hex(int(bpos))
                    except (TypeError, ValueError):
                        continue
        spec["bitfields"] = synthesized

    compute = spec.get("compute_arch")
    if isinstance(compute, dict):
        ops = compute.get("supported_ops")
        if isinstance(ops, list):
            for op in ops:
                if not isinstance(op, dict):
                    continue
                if "kernel" not in op:
                    op["kernel"] = KERNEL_BY_OP_NAME.get(op.get("name"))

    return spec


def is_v3(spec: dict) -> bool:
    return isinstance(spec, dict) and spec.get("schema_version") == SPEC_V3


def submission_mode(spec: dict) -> str:
    """2.0 specs are implicitly mmio_registers."""
    if not is_v3(spec):
        return SUBMISSION_MMIO
    sub = spec.get("submission")
    return sub.get("mode") if isinstance(sub, dict) else None


def completion_mode(spec: dict) -> str:
    """2.0 specs are implicitly poll."""
    if not is_v3(spec):
        return COMPLETION_POLL
    comp = spec.get("completion")
    return comp.get("mode") if isinstance(comp, dict) else None


def bar2_size_bytes(spec: dict) -> int:
    return parse_int(spec["pcie"]["bar2_vram_size_mb"], "bar2_vram_size_mb") * 1024 * 1024


def bar2_reserved_range(spec: dict) -> tuple[int, int]:
    """(offset, size) of the BAR2 window the driver must keep from clients."""
    if submission_mode(spec) != SUBMISSION_DESCRIPTOR:
        return (0, 0)
    return (bar2_size_bytes(spec) - BAR2_RESERVED_BYTES, BAR2_RESERVED_BYTES)


def descriptor_info(spec: dict) -> dict | None:
    """Resolved descriptor metadata; slot 0 sits at the reserved base."""
    if submission_mode(spec) != SUBMISSION_DESCRIPTOR:
        return None
    desc = spec["submission"]["descriptor"]
    offset, _ = bar2_reserved_range(spec)
    regs = {reg.get("role"): reg for reg in spec["registers"] if isinstance(reg, dict)}
    return {
        "magic": parse_int(desc["magic"], "submission.descriptor.magic"),
        "version": parse_int(desc["version"], "submission.descriptor.version"),
        "size": DESCRIPTOR_SIZE,
        "bar2_offset": offset,
        "offset_reg": parse_int(regs["desc_offset"]["offset"], "desc_offset.offset"),
        "length_reg": parse_int(regs["desc_length"]["offset"], "desc_length.offset"),
    }


def pack_descriptor(
    magic: int,
    version: int,
    opcode: int,
    src_a: int,
    src_b: int,
    dst: int,
    length: int,
    flags: int = 0,
) -> bytes:
    """Reference encoder for the fixed 32-byte LE descriptor."""
    return DESCRIPTOR_STRUCT.pack(
        magic, version, DESCRIPTOR_SIZE, opcode, src_a, src_b, dst, length, flags
    )


def unpack_descriptor(data: bytes) -> dict:
    values = DESCRIPTOR_STRUCT.unpack(bytes(data[:DESCRIPTOR_SIZE]))
    return {name: value for (name, _, _), value in zip(DESCRIPTOR_LAYOUT, values)}


def _validate_v3_modes(spec: dict, err) -> tuple[str | None, str | None]:
    submission = spec.get("submission")
    sub_mode = None
    if not isinstance(submission, dict):
        err("submission: required object in schema 3.0")
    else:
        for key in sorted(set(submission) - SUBMISSION_FIELDS):
            err(f"submission.{key}: unknown field")
        sub_mode = submission.get("mode")
        if sub_mode not in SUBMISSION_MODES:
            err(f"submission.mode: {sub_mode!r} is not in {list(SUBMISSION_MODES)}")
            sub_mode = None
        desc = submission.get("descriptor")
        if sub_mode == SUBMISSION_DESCRIPTOR:
            if not isinstance(desc, dict):
                err("submission.descriptor: required object for bar2_descriptor")
            else:
                for key in sorted(set(desc) - DESCRIPTOR_FIELDS):
                    err(f"submission.descriptor.{key}: unknown field")
                try:
                    magic = parse_int(desc.get("magic"), "submission.descriptor.magic")
                    if not 0 < magic <= UINT32_MAX:
                        err("submission.descriptor.magic: must be in 1..0xffffffff")
                except SpecError as exc:
                    for e in exc.errors:
                        err(e)
                try:
                    version = parse_int(
                        desc.get("version"), "submission.descriptor.version"
                    )
                    if not 0 < version <= 0xFFFF:
                        err("submission.descriptor.version: must be in 1..0xffff")
                except SpecError as exc:
                    for e in exc.errors:
                        err(e)
        elif sub_mode == SUBMISSION_MMIO and "descriptor" in submission:
            err("submission.descriptor: only valid with mode bar2_descriptor")

    completion = spec.get("completion")
    comp_mode = None
    if not isinstance(completion, dict):
        err("completion: required object in schema 3.0")
    else:
        for key in sorted(set(completion) - COMPLETION_FIELDS):
            err(f"completion.{key}: unknown field")
        comp_mode = completion.get("mode")
        if comp_mode not in COMPLETION_MODES:
            err(f"completion.mode: {comp_mode!r} is not in {list(COMPLETION_MODES)}")
            comp_mode = None
    return sub_mode, comp_mode


def validate(spec: dict) -> list[str]:
    """Return a list of human-readable errors. Empty means the spec is usable."""
    errors: list[str] = []

    def err(msg: str) -> None:
        errors.append(msg)

    if not isinstance(spec, dict):
        return ["root: expected a JSON object"]

    def reject_unknown(obj: dict, allowed: frozenset[str], path: str) -> None:
        for key in sorted(set(obj) - allowed):
            err(f"{path}.{key}: unknown field" if path else f"{key}: unknown field")

    version = spec.get("schema_version")
    v3 = version == SPEC_V3
    reject_unknown(spec, ROOT_FIELDS_V3 if v3 else ROOT_FIELDS, "")
    if version not in SPEC_VERSIONS:
        err(f"schema_version: expected one of {list(SPEC_VERSIONS)}, got {version!r}")
    if v3:
        sub_mode, comp_mode = _validate_v3_modes(spec, err)
    else:
        sub_mode, comp_mode = SUBMISSION_MMIO, COMPLETION_POLL
    descriptor_mode = sub_mode == SUBMISSION_DESCRIPTOR
    msi_mode = comp_mode == COMPLETION_MSI

    chip = spec.get("chip_name")
    if not isinstance(chip, str) or not chip:
        err("chip_name: required non-empty string")
    elif not is_ascii_c_identifier(chip):
        err(f"chip_name: {chip!r} is not an ASCII C identifier")

    dev = spec.get("qemu_device_name", "vnpu-pci")
    if not isinstance(dev, str) or not dev:
        err("qemu_device_name: required non-empty string")
    elif QEMU_DEVICE_RE.fullmatch(dev) is None:
        err(
            f"qemu_device_name: {dev!r} must start with a lowercase ASCII "
            "letter and contain lowercase letters, digits, or single hyphens"
        )

    # Historical specs may still carry device_node. It is QNX policy, validated
    # when present, and omitted from the hardware contract identity.
    if "device_node" in spec and not is_safe_device_node(spec.get("device_node")):
        err(
            "device_node: must match /dev/[A-Za-z0-9._+-]+ and must not contain '..'"
        )

    description = spec.get("description")
    if description is not None and not isinstance(description, str):
        err("description: must be a string")

    pcie = spec.get("pcie")
    if not isinstance(pcie, dict):
        err("pcie: required object")
        pcie = {}
    else:
        reject_unknown(pcie, PCIE_FIELDS, "pcie")
        msi = pcie.get("msi")
        if isinstance(msi, dict):
            reject_unknown(msi, MSI_FIELDS, "pcie.msi")
            if not v3:
                if msi.get("enabled") is not False:
                    err("pcie.msi.enabled: only false is supported by this profile")
            elif comp_mode is not None and msi.get("enabled") is not msi_mode:
                err(
                    f"pcie.msi.enabled: must be {str(msi_mode).lower()} "
                    f"for completion.mode {comp_mode!r}"
                )
            if msi.get("vectors") != MSI_VECTORS:
                err("pcie.msi.vectors: only 1 is supported by this profile")
        else:
            err("pcie.msi: required object")

    def parsed_int(obj: dict, key: str, path: str) -> int | None:
        try:
            return parse_int(obj.get(key), path)
        except SpecError as exc:
            errors.extend(exc.errors)
            return None

    vendor = parsed_int(pcie, "vendor_id", "pcie.vendor_id")
    device = parsed_int(pcie, "device_id", "pcie.device_id")
    revision = parsed_int(pcie, "revision_id", "pcie.revision_id")
    bar0 = parsed_int(pcie, "bar0_mmio_size_bytes", "pcie.bar0_mmio_size_bytes")
    bar2_mb = parsed_int(pcie, "bar2_vram_size_mb", "pcie.bar2_vram_size_mb")

    if vendor is not None and not 0 <= vendor <= 0xFFFF:
        err(f"pcie.vendor_id: {vendor:#x} out of 16-bit range")
    if device is not None and not 0 <= device <= 0xFFFF:
        err(f"pcie.device_id: {device:#x} out of 16-bit range")
    if revision is not None and not 0 <= revision <= 0xFF:
        err(f"pcie.revision_id: {revision:#x} out of 8-bit range")
    if bar0 is not None and (
        not is_power_of_two(bar0) or not BAR0_MIN <= bar0 <= BAR0_MAX
    ):
        err(
            f"pcie.bar0_mmio_size_bytes: {bar0} must be a power of two "
            f"in [{BAR0_MIN}, {BAR0_MAX}]"
        )
    if bar2_mb is not None and (
        not is_power_of_two(bar2_mb) or not BAR2_MB_MIN <= bar2_mb <= BAR2_MB_MAX
    ):
        err(
            f"pcie.bar2_vram_size_mb: {bar2_mb} must be a power of two "
            f"in [{BAR2_MB_MIN}, {BAR2_MB_MAX}]"
        )

    compute = spec.get("compute_arch")
    if not isinstance(compute, dict):
        err("compute_arch: required object")
        ops: list = []
    else:
        reject_unknown(compute, COMPUTE_FIELDS, "compute_arch")
        macs = parsed_int(compute, "mac_units", "compute_arch.mac_units")
        clock = parsed_int(compute, "clock_mhz", "compute_arch.clock_mhz")
        if macs is not None and not 0 < macs <= UINT32_MAX:
            err("compute_arch.mac_units: must be in 1..0xffffffff")
        if clock is not None and not 0 < clock <= UINT32_MAX:
            err("compute_arch.clock_mhz: must be in 1..0xffffffff")
        ops = compute.get("supported_ops")
        if not isinstance(ops, list) or not ops:
            err("compute_arch.supported_ops: required non-empty array")
            ops = []

    seen_op_names: set[str] = set()
    seen_op_codes: dict[int, str] = {}
    kernels_used: set[str | None] = set()
    for i, op in enumerate(ops):
        where = f"compute_arch.supported_ops[{i}]"
        if not isinstance(op, dict):
            err(f"{where}: expected object")
            continue
        reject_unknown(op, OP_FIELDS, where)
        name = op.get("name")
        if not isinstance(name, str) or not name:
            err(f"{where}: name is required")
            name = f"<op{i}>"
        elif not is_ascii_c_identifier(name):
            err(f"{where}.name: {name!r} is not an ASCII C identifier")
        elif name in seen_op_names:
            err(f"{where} ({name}): duplicate operator name")
        else:
            seen_op_names.add(name)
        code = parsed_int(op, "code", f"{where}.code")
        if code is not None and not 0 <= code <= 0xFFFFFFFF:
            err(f"{where}.code: {code:#x} is outside unsigned 32-bit range")
        if code is not None and code in seen_op_codes:
            err(
                f"{where} ({name}): code {code:#x} duplicates "
                f"{seen_op_codes[code]}"
            )
        elif code is not None:
            seen_op_codes[code] = name
        kernel = op.get("kernel")
        kernels_used.add(kernel)
        if kernel is not None and kernel not in KERNELS_BUILTIN:
            err(
                f"{where} ({name}): kernel {kernel!r} is not in "
                f"{sorted(KERNELS_BUILTIN)}"
            )

    registers = spec.get("registers")
    if not isinstance(registers, list) or not registers:
        err("registers: required non-empty array")
        return errors

    seen_offsets: dict[int, str] = {}
    seen_register_names: dict[str, str] = {}
    roles_single: dict[str, str] = {}
    for i, reg in enumerate(registers):
        where = _reg_where(i, reg if isinstance(reg, dict) else {})
        if not isinstance(reg, dict):
            err(f"{where}: expected object")
            continue
        reject_unknown(reg, REGISTER_FIELDS, f"registers[{i}]")
        name = reg.get("name")
        if not isinstance(name, str) or not name:
            err(f"{where}: name is required")
        elif not is_ascii_c_identifier(name):
            err(f"registers[{i}].name: {name!r} is not an ASCII C identifier")
        elif name in seen_register_names:
            err(
                f"registers[{i}].name: {name!r} duplicates "
                f"{seen_register_names[name]}"
            )
        else:
            seen_register_names[name] = f"registers[{i}]"
        desc = reg.get("desc")
        if not isinstance(desc, str):
            err(f"registers[{i}].desc: required string")
        access = reg.get("access")
        if access == "RW1C" and not v3:
            err(f"{where}: access RW1C requires schema_version '3.0'")
        elif access not in (ACCESS_V3 if v3 else ACCESS_V2):
            err(f"{where}: access must be {' or '.join(ACCESS_V3 if v3 else ACCESS_V2)}")
        offset = parsed_int(reg, "offset", f"{where}.offset")
        default = parsed_int(reg, "default", f"{where}.default")
        if default is not None and not 0 <= default <= UINT32_MAX:
            err(f"{where}.default: {default} is outside unsigned 32-bit range")
        if offset is None:
            continue
        if offset & 3:
            err(f"{where}: offset {offset:#x} is not 4-byte aligned")
        if offset < 0 or (bar0 is not None and offset + 4 > bar0):
            err(f"{where}: offset {offset:#x} is outside BAR0 size {bar0}")
        if offset in seen_offsets:
            err(
                f"{where}: offset {offset:#x} duplicates "
                f"{seen_offsets[offset]}"
            )
        else:
            seen_offsets[offset] = where

        role = reg.get("role")
        if role is None:
            err(f"{where}: role is required (closed set: {sorted(ROLES_ALL)})")
            continue
        if role not in ROLES_ALL:
            err(f"{where}: role {role!r} is not in {sorted(ROLES_ALL)}")
            continue
        if role in ROLES_V3_SINGLE and not v3:
            err(f"{where}: role {role!r} requires schema_version '3.0'")
            continue
        if role in DESCRIPTOR_ROLES and sub_mode == SUBMISSION_MMIO:
            err(
                f"{where}: role {role!r} is only valid with submission "
                f"{SUBMISSION_DESCRIPTOR!r}"
            )
        if role in ROLES_SINGLE:
            if role in roles_single:
                err(
                    f"{where}: role {role!r} already used by "
                    f"{roles_single[role]}"
                )
            else:
                roles_single[role] = where
        if role in RO_ROLES and access == "RW":
            err(f"{where}: role {role!r} must be RO")
        if role in RW_ROLES and access == "RO":
            err(f"{where}: role {role!r} must be RW")
        if role in RW1C_ROLES and access != "RW1C":
            err(f"{where}: role {role!r} must be RW1C")
        if access == "RW1C" and role not in RW1C_ROLES:
            err(f"{where}: access RW1C is only allowed on {sorted(RW1C_ROLES)}")

        bits = reg.get("bits") or {}
        if bits and role not in BIT_ROLES:
            if v3:
                err(f"{where}: bits are only allowed on ctrl/status/irq_status registers")
            else:
                err(f"{where}: bits are only allowed on ctrl/status registers")
        if not isinstance(bits, dict):
            err(f"{where}: bits must be an object")
            continue
        seen_bitpos: dict[int, str] = {}
        for bname, bpos in bits.items():
            bwhere = f"{where}.bits.{bname}"
            if not is_ascii_c_identifier(bname):
                err(f"{bwhere}: bit name is not an ASCII C identifier")
            try:
                if isinstance(bpos, bool):
                    raise TypeError
                pos = int(bpos)
            except (TypeError, ValueError):
                err(f"{bwhere}: bit position must be an integer 0..31")
                continue
            if not 0 <= pos <= 31:
                err(f"{bwhere}: bit position {pos} is not in 0..31")
                continue
            if pos in seen_bitpos:
                err(f"{bwhere}: bit {pos} already used by {seen_bitpos[pos]}")
            else:
                seen_bitpos[pos] = bname

    required_roles = [
        role for role in ROLES_REQUIRED
        if not (descriptor_mode and role in ROLES_OPERANDS)
    ]
    if descriptor_mode:
        required_roles.extend(DESCRIPTOR_ROLES)
    if msi_mode:
        required_roles.append("irq_status")
    for role in required_roles:
        if role not in roles_single:
            if role in ROLES_V3_SINGLE:
                err(
                    f"registers: missing required role {role!r} "
                    f"(submission {sub_mode!r}, completion {comp_mode!r})"
                )
            else:
                err(f"registers: missing required role {role!r}")

    ctrl = _find_role(spec, "ctrl")
    if ctrl is not None:
        bits = ctrl.get("bits") or {}
        for bname in CTRL_BITS_REQUIRED:
            if bname not in bits:
                err(f"registers (ctrl): missing required bit {bname}")
        if msi_mode and "CTRL_IRQ_EN" not in bits:
            err("registers (ctrl): completion 'msi' requires bit CTRL_IRQ_EN")
        for bname in bits:
            if bname not in CTRL_BITS_REQUIRED + CTRL_BITS_OPTIONAL:
                err(
                    f"registers (ctrl).bits.{bname}: unknown ctrl bit "
                    f"(expected {CTRL_BITS_REQUIRED + CTRL_BITS_OPTIONAL})"
                )

    status = _find_role(spec, "status")
    if status is not None:
        bits = status.get("bits") or {}
        for bname in STATUS_BITS_REQUIRED:
            if bname not in bits:
                err(f"registers (status): missing required bit {bname}")
        for bname in bits:
            if bname not in STATUS_BITS_REQUIRED:
                err(
                    f"registers (status).bits.{bname}: unknown status bit "
                    f"(expected {STATUS_BITS_REQUIRED})"
                )

    irq = _find_role(spec, "irq_status") if v3 else None
    if irq is not None:
        bits = irq.get("bits") or {}
        for bname in IRQ_BITS_REQUIRED:
            if bname not in bits:
                err(f"registers (irq_status): missing required bit {bname}")
        for bname in bits:
            if bname not in IRQ_BITS_REQUIRED:
                err(
                    f"registers (irq_status).bits.{bname}: unknown irq bit "
                    f"(expected {IRQ_BITS_REQUIRED})"
                )

    needs_src_b = any(k in KERNELS_NEED_SRC_B for k in kernels_used)
    if needs_src_b and not descriptor_mode and "src_b" not in roles_single:
        err("registers: missing role 'src_b' required by a binary kernel")

    reg_bits: dict[str, int] = {}
    for reg in registers:
        if not isinstance(reg, dict):
            continue
        for bname, bpos in (reg.get("bits") or {}).items():
            try:
                if isinstance(bpos, bool):
                    raise TypeError
                reg_bits[str(bname)] = int(bpos)
            except (TypeError, ValueError):
                continue

    bitfields = spec.get("bitfields") or {}
    legacy_bits: dict[str, int] = {}
    if not isinstance(bitfields, dict):
        err("bitfields: must be an object")
    else:
        for bname, bval in bitfields.items():
            if not is_ascii_c_identifier(bname):
                err(f"bitfields.{bname}: bit name is not an ASCII C identifier")
            try:
                mask = parse_int(bval, f"bitfields.{bname}")
            except SpecError as exc:
                errors.extend(exc.errors)
                continue
            pos = _bit_position_from_mask(mask)
            if pos is None:
                err(f"bitfields.{bname}: {bval!r} is not a single-bit mask")
                continue
            if pos > 31:
                err(f"bitfields.{bname}: bit position {pos} is not in 0..31")
                continue
            legacy_bits[bname] = pos
            if bname not in reg_bits:
                err(
                    f"bitfields.{bname}: unknown bit "
                    "(not present on normalized register bits)"
                )
            elif reg_bits[bname] != pos:
                err(
                    f"bitfields.{bname}: mismatch, value {bval} does not match "
                    f"bits position {reg_bits[bname]} "
                    f"(mask {bitmask_hex(reg_bits[bname])})"
                )
        missing = sorted(name for name in reg_bits if name not in legacy_bits)
        if missing:
            err(
                "bitfields: partial legacy map, missing "
                + ", ".join(missing)
            )

    return errors


def load_and_validate(path: str | Path) -> dict:
    spec = normalize(load_raw(path))
    errors = validate(spec)
    if errors:
        raise SpecError(errors)
    return spec


def semantic_contract(spec: dict) -> dict:
    """Return the canonical behavior-relevant form used for contract identity."""
    spec = normalize(spec)
    pcie = spec["pcie"]
    compute = spec["compute_arch"]
    ops = [
        {
            "name": op["name"],
            "code": parse_int(op["code"], "code"),
            "kernel": op.get("kernel"),
        }
        for op in compute["supported_ops"]
    ]
    registers = [
        {
            "name": reg["name"],
            "offset": parse_int(reg["offset"], "offset"),
            "access": reg["access"],
            "default": parse_int(reg["default"], "default"),
            "role": reg["role"],
            "bits": {
                name: int(pos) for name, pos in sorted((reg.get("bits") or {}).items())
            },
        }
        for reg in spec["registers"]
    ]
    contract = {
        "schema_version": spec["schema_version"],
        "chip_name": spec["chip_name"],
        "qemu_device_name": spec["qemu_device_name"],
        "pcie": {
            "vendor_id": parse_int(pcie["vendor_id"], "vendor_id"),
            "device_id": parse_int(pcie["device_id"], "device_id"),
            "revision_id": parse_int(pcie["revision_id"], "revision_id"),
            "bar0_mmio_size_bytes": parse_int(
                pcie["bar0_mmio_size_bytes"], "bar0_mmio_size_bytes"
            ),
            "bar2_vram_size_mb": parse_int(
                pcie["bar2_vram_size_mb"], "bar2_vram_size_mb"
            ),
            "msi": pcie.get("msi", {"enabled": False, "vectors": 1}),
        },
        "compute_arch": {
            "mac_units": parse_int(compute["mac_units"], "mac_units"),
            "clock_mhz": parse_int(compute["clock_mhz"], "clock_mhz"),
            "supported_ops": sorted(ops, key=lambda op: op["name"]),
        },
        "registers": sorted(registers, key=lambda reg: (reg["offset"], reg["name"])),
    }
    if is_v3(spec):
        # 2.0 identities must stay byte-stable, so these keys exist only in 3.0.
        descriptor = descriptor_info(spec)
        reserved_offset, reserved_size = bar2_reserved_range(spec)
        submission: dict[str, Any] = {"mode": submission_mode(spec)}
        if descriptor is not None:
            submission["descriptor"] = {
                "magic": descriptor["magic"],
                "version": descriptor["version"],
                "size": descriptor["size"],
                "bar2_offset": descriptor["bar2_offset"],
                "offset_reg": descriptor["offset_reg"],
                "length_reg": descriptor["length_reg"],
                "layout": [list(field) for field in DESCRIPTOR_LAYOUT],
            }
            submission["bar2_reserved"] = {
                "offset": reserved_offset,
                "size": reserved_size,
            }
        contract["submission"] = submission
        contract["completion"] = {"mode": completion_mode(spec)}
    return contract


def contract_id(spec: dict) -> str:
    canonical = json.dumps(
        semantic_contract(spec), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
