#!/usr/bin/env python3
"""Recipe profile schema 1.1/2.0: SW-owned logical API programming sequences.

A recipe names registers, bits, hardware operations, and stable API
arguments. It does not carry numeric offsets, masks, or opcodes. The
compiler resolves those symbols against a validated hardware spec.

Templates are named step lists. An operation uses inline steps or one
template, never both. Templates do not call other templates, so nesting
and cycles are rejected. ``write_hw_op`` inside a template may omit
``hw_op`` or set it to the placeholder ``$hw_op``; compilation binds
``operation.hw_op``. A different concrete name is an illegal override.
Runtime tables contain only resolved numeric steps.

``read_expect`` compares ``(register & mask)`` with a numeric expected
value, or with the register's spec default when ``expected`` is
``default``. The engine returns ENODEV on mismatch.

Schema 2.0 adds two actions; 1.1 rejects them:

* ``write_descriptor`` (submission ``bar2_descriptor``): the engine fills
  the fixed 32-byte descriptor at the backend's descriptor BAR2 offset with
  magic/version/size, the bound hw opcode, the API args, and ``flags``,
  then writes that BAR2 offset to ``register`` (role ``desc_offset``,
  resolved as ``descriptor.offset_reg``) and the fixed 32-byte length to
  ``descriptor.length_reg`` (role ``desc_length``). It binds ``hw_op`` exactly like ``write_hw_op`` and counts as the
  operation's single hw_op step.
* ``wait_irq`` (completion ``msi``): wait up to ``timeout_ms`` for the MSI,
  require ``register`` (role ``irq_status``, RW1C) to have any of ``bits``
  set, then acknowledge them by writing those bits back.

Cross validation is per model: descriptor submission forbids
``write_hw_op``/``write_arg``; MSI completion requires exactly one
``wait_irq`` after the hw_op step; poll completion forbids ``wait_irq``.
RW1C registers accept only ``write_imm`` among writes.

Every operation reads exactly one ``status`` result and it must follow the
completion step (``wait_irq`` or the poll). Descriptor and MSI operations
need exactly one ``set_bits`` of CTRL_START in the order ``write_descriptor``,
START, completion. ``wait_irq`` must list IRQ_DONE and IRQ_ERR.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import schema

SCHEMA_VERSION = "1.1"
SCHEMA_VERSION_V2 = "2.0"
SCHEMA_VERSIONS = (SCHEMA_VERSION, SCHEMA_VERSION_V2)
MAX_POLL_ITERATIONS = 1_000_000
MAX_IRQ_TIMEOUT_MS = 60_000
HW_OP_PLACEHOLDER = "$hw_op"
EXPECTED_DEFAULT = "default"

ACTIONS = (
    "write_arg",
    "write_imm",
    "write_hw_op",
    "set_bits",
    "clear_bits",
    "poll_any",
    "poll_all",
    "read_result",
    "read_expect",
    "end",
    "write_descriptor",
    "wait_irq",
)
ACTION_FIELDS = {
    "write_arg": frozenset({"action", "register", "arg"}),
    "write_imm": frozenset({"action", "register", "value"}),
    "write_hw_op": frozenset({"action", "register", "hw_op"}),
    "set_bits": frozenset({"action", "register", "bits"}),
    "clear_bits": frozenset({"action", "register", "bits"}),
    "poll_any": frozenset({"action", "register", "bits", "max_iterations"}),
    "poll_all": frozenset({"action", "register", "bits", "max_iterations"}),
    "read_result": frozenset({"action", "register", "result"}),
    "read_expect": frozenset({"action", "register", "mask", "expected"}),
    "end": frozenset({"action"}),
    "write_descriptor": frozenset({"action", "register", "hw_op", "flags"}),
    "wait_irq": frozenset({"action", "register", "bits", "timeout_ms"}),
}
V2_ACTIONS = frozenset({"write_descriptor", "wait_irq"})
HW_OP_ACTIONS = frozenset({"write_hw_op", "write_descriptor"})
WRITE_ACTIONS = frozenset({
    "write_arg", "write_imm", "write_hw_op", "set_bits", "clear_bits",
    "write_descriptor",
})
READ_ACTIONS = frozenset({
    "poll_any", "poll_all", "read_result", "read_expect", "wait_irq",
})
BIT_ACTIONS = frozenset({"set_bits", "clear_bits", "poll_any", "poll_all", "wait_irq"})
POLL_ACTIONS = frozenset({"poll_any", "poll_all"})
RW1C_WRITE_ACTIONS = frozenset({"write_imm"})
DESCRIPTOR_FORBIDDEN = frozenset({"write_hw_op", "write_arg"})
API_ARGS = frozenset({"src_a", "src_b", "dst", "len"})
API_RESULTS = frozenset({"status", "cycles"})
ROOT_FIELDS = frozenset({
    "schema_version", "profile_name", "device_node", "description",
    "templates", "lifecycle", "operations",
})
RESULT_ROLE = {"status": "status", "cycles": "cycles"}
LIFECYCLE_ORDER = ("probe", "init", "reset", "shutdown")
LIFECYCLE_FIELDS = frozenset(LIFECYCLE_ORDER)
OPERATION_FIELDS = frozenset({"logical_op", "hw_op", "steps", "template"})
TEMPLATE_FIELDS = frozenset({"steps"})
LIFECYCLE_FORBIDDEN = frozenset({
    "write_arg", "read_result", "write_descriptor", "wait_irq",
})
OVERRIDE_FIELDS = frozenset({
    "override", "overrides", "hw_op_override", "step_overrides",
})


class RecipeError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__(schema.format_errors(self.errors))


def load_raw(path: str | Path) -> dict:
    with Path(path).open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise RecipeError(["root: expected a JSON object"])
    return data


def _hash_payload(payload: dict) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _take_int(
    value: Any, path: str, errors: list[str], low: int, high: int
) -> int | None:
    try:
        parsed = schema.parse_int(value, path)
    except schema.SpecError as exc:
        errors.extend(exc.errors)
        return None
    if not low <= parsed <= high:
        errors.append(f"{path}: must be in {low}..{high}")
        return None
    return parsed


def _identifier(value: Any, path: str, errors: list[str]) -> bool:
    if not schema.is_ascii_c_identifier(value):
        errors.append(f"{path}: {value!r} is not an ASCII C identifier")
        return False
    return True


def _reject_unknown(obj: dict, allowed: frozenset[str], path: str, errors: list[str]) -> None:
    for key in sorted(set(obj) - allowed):
        where = f"{path}.{key}" if path else key
        if key == "template":
            errors.append(f"{where}: template nesting is not allowed")
        elif key in OVERRIDE_FIELDS:
            errors.append(f"{where}: illegal override")
        else:
            errors.append(f"{where}: unknown field")


def _scan_placeholders(value: Any, path: str, errors: list[str], *, allow_hw_op: bool) -> None:
    if isinstance(value, str) and value.startswith("$"):
        if not (allow_hw_op and value == HW_OP_PLACEHOLDER):
            errors.append(f"{path}: unknown placeholder {value!r}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _scan_placeholders(item, f"{path}[{index}]", errors, allow_hw_op=False)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _scan_placeholders(
                item,
                f"{path}.{key}",
                errors,
                allow_hw_op=allow_hw_op and key == "hw_op",
            )


def _validate_step(
    step: Any,
    path: str,
    errors: list[str],
    *,
    lifecycle: bool,
    in_template: bool,
    version: Any = SCHEMA_VERSION,
) -> None:
    if not isinstance(step, dict):
        errors.append(f"{path}: expected object")
        return
    _scan_placeholders(step, path, errors, allow_hw_op=in_template)
    action = step.get("action")
    if not isinstance(action, str):
        errors.append(f"{path}.action: required string")
        _reject_unknown(step, frozenset({"action"}), path, errors)
        return
    if action == "template":
        errors.append(f"{path}.action: template nesting is not allowed")
        return
    if action not in ACTION_FIELDS:
        errors.append(f"{path}.action: unknown action {action!r}")
        _reject_unknown(step, frozenset({"action"}), path, errors)
        return
    if action in V2_ACTIONS and version != SCHEMA_VERSION_V2:
        errors.append(
            f"{path}.action: {action} requires recipe schema_version "
            f"{SCHEMA_VERSION_V2!r} (got {version!r})"
        )
        return
    _reject_unknown(step, ACTION_FIELDS[action], path, errors)
    if lifecycle and action in LIFECYCLE_FORBIDDEN:
        errors.append(
            f"{path}.action: {action} is not valid in a lifecycle recipe"
        )
    if action == "end":
        return

    register = step.get("register")
    if not isinstance(register, str):
        errors.append(f"{path}.register: required string")
    elif not register.startswith("$"):
        _identifier(register, f"{path}.register", errors)

    if action == "write_arg":
        arg = step.get("arg")
        if isinstance(arg, str) and arg.startswith("$"):
            return
        if arg not in API_ARGS:
            errors.append(
                f"{path}.arg: {arg!r} is not a stable API argument "
                f"{sorted(API_ARGS)}"
            )
    elif action == "write_imm":
        if "value" not in step:
            errors.append(f"{path}.value: required")
        elif isinstance(step.get("value"), str) and str(step.get("value")).startswith("$"):
            return
        else:
            _take_int(step.get("value"), f"{path}.value", errors, 0, schema.UINT32_MAX)
    elif action in HW_OP_ACTIONS:
        if action == "write_descriptor" and "flags" in step:
            flags = step.get("flags")
            if not (isinstance(flags, str) and flags.startswith("$")):
                _take_int(flags, f"{path}.flags", errors, 0, schema.UINT32_MAX)
        if "hw_op" not in step:
            if not in_template:
                errors.append(f"{path}.hw_op: required string")
            return
        hw_op = step.get("hw_op")
        if hw_op == HW_OP_PLACEHOLDER:
            if not in_template:
                errors.append(
                    f"{path}.hw_op: unknown placeholder {HW_OP_PLACEHOLDER!r}"
                )
            return
        if isinstance(hw_op, str) and hw_op.startswith("$"):
            return
        if not isinstance(hw_op, str):
            errors.append(f"{path}.hw_op: required string")
        else:
            _identifier(hw_op, f"{path}.hw_op", errors)
    elif action in BIT_ACTIONS:
        bits = step.get("bits")
        if not isinstance(bits, list) or not bits:
            errors.append(f"{path}.bits: required non-empty array")
        else:
            seen: set[str] = set()
            for index, bit in enumerate(bits):
                bpath = f"{path}.bits[{index}]"
                if not isinstance(bit, str):
                    errors.append(f"{bpath}: expected string")
                    continue
                if bit.startswith("$"):
                    continue
                if not _identifier(bit, bpath, errors):
                    continue
                if bit in seen:
                    errors.append(f"{bpath}: duplicate bit {bit!r}")
                seen.add(bit)
        if action == "wait_irq":
            timeout = step.get("timeout_ms")
            if "timeout_ms" not in step:
                errors.append(f"{path}.timeout_ms: required")
            elif not (isinstance(timeout, str) and timeout.startswith("$")):
                parsed = _take_int(
                    timeout, f"{path}.timeout_ms", errors, 0, MAX_IRQ_TIMEOUT_MS
                )
                if parsed == 0:
                    errors.append(
                        f"{path}.timeout_ms: irq wait must be bounded and non-zero"
                    )
        if action in POLL_ACTIONS:
            if "max_iterations" not in step:
                errors.append(f"{path}.max_iterations: required")
            elif (
                isinstance(step.get("max_iterations"), str)
                and str(step.get("max_iterations")).startswith("$")
            ):
                return
            else:
                parsed = _take_int(
                    step.get("max_iterations"),
                    f"{path}.max_iterations",
                    errors,
                    0,
                    MAX_POLL_ITERATIONS,
                )
                if parsed == 0:
                    errors.append(
                        f"{path}.max_iterations: poll bound must be finite "
                        "and non-zero"
                    )
    elif action == "read_result":
        result = step.get("result")
        if isinstance(result, str) and result.startswith("$"):
            return
        if result not in API_RESULTS:
            errors.append(
                f"{path}.result: {result!r} is not a stable API result "
                f"{sorted(API_RESULTS)}"
            )
    elif action == "read_expect":
        mask = None
        if "mask" not in step:
            errors.append(f"{path}.mask: required")
        elif isinstance(step.get("mask"), str) and str(step.get("mask")).startswith("$"):
            pass
        else:
            mask = _take_int(
                step.get("mask"), f"{path}.mask", errors, 0, schema.UINT32_MAX
            )
            if mask == 0:
                errors.append(f"{path}.mask: must be non-zero")
                mask = None
        if "expected" not in step:
            errors.append(f"{path}.expected: required")
            return
        expected = step.get("expected")
        if expected == EXPECTED_DEFAULT:
            return
        if isinstance(expected, str) and expected.startswith("$"):
            return
        parsed_expected = _take_int(
            expected, f"{path}.expected", errors, 0, schema.UINT32_MAX
        )
        if (
            mask is not None
            and parsed_expected is not None
            and (parsed_expected & mask) != parsed_expected
        ):
            errors.append(f"{path}.expected: bits outside mask")


def _validate_sequence(
    steps: Any,
    path: str,
    errors: list[str],
    *,
    lifecycle: bool,
    in_template: bool,
    require_hw_op: str | None,
    version: Any = SCHEMA_VERSION,
) -> None:
    if not isinstance(steps, list):
        errors.append(f"{path}: expected array")
        return
    if lifecycle and not steps:
        return
    if not steps:
        errors.append(f"{path}: required non-empty array")
        return
    hw_op_count = 0
    for index, step in enumerate(steps):
        spath = f"{path}[{index}]"
        _validate_step(
            step,
            spath,
            errors,
            lifecycle=lifecycle,
            in_template=in_template,
            version=version,
        )
        if not isinstance(step, dict):
            continue
        action = step.get("action")
        if action == "end" and index != len(steps) - 1:
            errors.append(f"{spath}: end must be the final step")
        if action in HW_OP_ACTIONS:
            hw_op_count += 1
            named = step.get("hw_op")
            if (
                require_hw_op is not None
                and isinstance(named, str)
                and named != HW_OP_PLACEHOLDER
                and not named.startswith("$")
                and named != require_hw_op
            ):
                errors.append(
                    f"{spath}.hw_op: {named!r} does not match "
                    f"operation hw_op {require_hw_op!r}"
                )
    last = steps[-1]
    if not isinstance(last, dict) or last.get("action") != "end":
        errors.append(f"{path}: last action must be end")
    if (require_hw_op is not None or in_template) and hw_op_count != 1:
        if version == SCHEMA_VERSION_V2:
            errors.append(
                f"{path}: exactly one write_hw_op or write_descriptor is "
                f"required, found {hw_op_count}"
            )
        else:
            errors.append(
                f"{path}: exactly one write_hw_op is required, found {hw_op_count}"
            )


def _template_table(document: dict) -> dict[str, Any]:
    templates = document.get("templates")
    if isinstance(templates, dict):
        return templates
    return {}


def _bind_template(
    operation: dict, templates: dict, path: str, errors: list[str]
) -> None:
    """Reject a template hw_op that disagrees with operation.hw_op."""
    name = operation.get("template")
    if not isinstance(name, str):
        return
    body = templates.get(name)
    if not isinstance(body, dict) or not isinstance(body.get("steps"), list):
        return
    op_hw = operation.get("hw_op")
    if not isinstance(op_hw, str):
        return
    for step in body["steps"]:
        if not isinstance(step, dict) or step.get("action") not in HW_OP_ACTIONS:
            continue
        specified = step.get("hw_op", HW_OP_PLACEHOLDER)
        if specified == HW_OP_PLACEHOLDER or "hw_op" not in step:
            continue
        if isinstance(specified, str) and specified.startswith("$"):
            continue
        if specified != op_hw:
            errors.append(
                f"{path}: illegal override: template hw_op {specified!r} "
                f"does not match operation.hw_op {op_hw!r}"
            )
            return


def validate_document(document: dict) -> list[str]:
    """Schema checks that do not need the hardware spec."""
    errors: list[str] = []
    if not isinstance(document, dict):
        return ["root: expected a JSON object"]
    _reject_unknown(document, ROOT_FIELDS, "", errors)
    version = document.get("schema_version")
    if version not in SCHEMA_VERSIONS:
        errors.append(
            f"schema_version: expected one of {list(SCHEMA_VERSIONS)}, "
            f"got {version!r}"
        )
    profile = document.get("profile_name")
    if not isinstance(profile, str):
        errors.append("profile_name: required string")
    else:
        _identifier(profile, "profile_name", errors)
    if not schema.is_safe_device_node(document.get("device_node")):
        errors.append(
            "device_node: must match /dev/[A-Za-z0-9._+-]+ and must not contain '..'"
        )
    description = document.get("description", "")
    if "description" in document and not isinstance(description, str):
        errors.append("description: must be a string")

    templates = document.get("templates")
    template_names: set[str] = set()
    if not isinstance(templates, dict):
        errors.append("templates: required object")
        templates = {}
    else:
        for name, body in templates.items():
            tpath = f"templates.{name}"
            if not _identifier(name, tpath, errors):
                continue
            template_names.add(name)
            if not isinstance(body, dict):
                errors.append(f"{tpath}: expected object")
                continue
            if "template" in body:
                errors.append(f"{tpath}.template: template nesting is not allowed")
            _reject_unknown(body, TEMPLATE_FIELDS, tpath, errors)
            _validate_sequence(
                body.get("steps"),
                f"{tpath}.steps",
                errors,
                lifecycle=False,
                in_template=True,
                require_hw_op=None,
                version=version,
            )

    lifecycle = document.get("lifecycle")
    if not isinstance(lifecycle, dict):
        errors.append("lifecycle: required object")
    else:
        _reject_unknown(lifecycle, LIFECYCLE_FIELDS, "lifecycle", errors)
        for name in LIFECYCLE_ORDER:
            if name not in lifecycle:
                errors.append(f"lifecycle.{name}: required array")
                continue
            _validate_sequence(
                lifecycle.get(name),
                f"lifecycle.{name}",
                errors,
                lifecycle=True,
                in_template=False,
                require_hw_op=None,
                version=version,
            )

    operations = document.get("operations")
    if not isinstance(operations, list) or not operations:
        errors.append("operations: required non-empty array")
        return errors

    seen_logical: dict[str, str] = {}
    for index, operation in enumerate(operations):
        path = f"operations[{index}]"
        if not isinstance(operation, dict):
            errors.append(f"{path}: expected object")
            continue
        _reject_unknown(operation, OPERATION_FIELDS, path, errors)
        logical = operation.get("logical_op")
        if logical not in schema.LOGICAL_OPS:
            errors.append(
                f"{path}.logical_op: {logical!r} is not in {sorted(schema.LOGICAL_OPS)}"
            )
        elif logical in seen_logical:
            errors.append(
                f"{path}.logical_op: {logical!r} duplicates {seen_logical[logical]}"
            )
        else:
            seen_logical[logical] = path
        hw_op = operation.get("hw_op")
        if not isinstance(hw_op, str):
            errors.append(f"{path}.hw_op: required string")
            hw_op = None
        else:
            _identifier(hw_op, f"{path}.hw_op", errors)
        has_steps = "steps" in operation
        has_template = "template" in operation
        if has_steps and has_template:
            errors.append(f"{path}: inline steps and template conflict")
        elif not has_steps and not has_template:
            errors.append(f"{path}: steps or template is required")
        elif has_template:
            tname = operation.get("template")
            if not isinstance(tname, str):
                errors.append(f"{path}.template: required string")
            elif not schema.is_ascii_c_identifier(tname):
                errors.append(
                    f"{path}.template: {tname!r} is not an ASCII C identifier"
                )
            elif tname not in template_names:
                errors.append(f"{path}.template: unknown template {tname!r}")
            else:
                _bind_template(operation, templates, path, errors)
        else:
            _validate_sequence(
                operation.get("steps"),
                f"{path}.steps",
                errors,
                lifecycle=False,
                in_template=False,
                require_hw_op=hw_op,
                version=version,
            )
    return errors


def _registers(spec: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for reg in spec.get("registers") or []:
        if isinstance(reg, dict) and isinstance(reg.get("name"), str):
            found[reg["name"]] = reg
    return found


def _hw_ops(spec: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    compute = spec.get("compute_arch") or {}
    for op in compute.get("supported_ops") or []:
        if isinstance(op, dict) and isinstance(op.get("name"), str):
            found[op["name"]] = op
    return found


def _model(spec: dict) -> tuple[str | None, str | None]:
    return schema.submission_mode(spec), schema.completion_mode(spec)


def _cross_step(
    step: Any,
    path: str,
    errors: list[str],
    registers: dict[str, dict],
    hw_ops: dict[str, dict],
    model: tuple[str | None, str | None] = (
        schema.SUBMISSION_MMIO, schema.COMPLETION_POLL,
    ),
) -> None:
    if not isinstance(step, dict):
        return
    action = step.get("action")
    if action not in ACTION_FIELDS or action == "end":
        return
    submission, completion = model
    if action == "write_descriptor" and submission != schema.SUBMISSION_DESCRIPTOR:
        errors.append(
            f"{path}.action: write_descriptor requires submission "
            f"{schema.SUBMISSION_DESCRIPTOR!r}, spec has {submission!r}"
        )
    if action in DESCRIPTOR_FORBIDDEN and submission == schema.SUBMISSION_DESCRIPTOR:
        errors.append(
            f"{path}.action: {action} is not valid with submission "
            f"{schema.SUBMISSION_DESCRIPTOR!r}; the descriptor carries the "
            "opcode and operands"
        )
    if action == "wait_irq" and completion != schema.COMPLETION_MSI:
        errors.append(
            f"{path}.action: wait_irq requires completion "
            f"{schema.COMPLETION_MSI!r}, spec has {completion!r}"
        )
    reg = None
    reg_name = step.get("register")
    if isinstance(reg_name, str) and schema.is_ascii_c_identifier(reg_name):
        reg = registers.get(reg_name)
        if reg is None:
            errors.append(f"{path}.register: unknown register {reg_name!r}")
    access = reg.get("access") if reg is not None else None
    if reg is not None and action in WRITE_ACTIONS:
        if access == "RW1C":
            if action not in RW1C_WRITE_ACTIONS:
                errors.append(
                    f"{path}.register: {reg.get('name')} is RW1C, {action} "
                    "would clear unrelated bits; use write_imm"
                )
        elif access != "RW":
            errors.append(
                f"{path}.register: {reg.get('name')} is {access}, "
                f"{action} requires RW"
            )
    if reg is not None and action in READ_ACTIONS and access not in ("RO", "RW", "RW1C"):
        errors.append(
            f"{path}.register: {reg.get('name')} is not readable"
        )
    if reg is not None and action in BIT_ACTIONS and isinstance(step.get("bits"), list):
        owned = reg.get("bits") or {}
        for bit in step["bits"]:
            if (
                isinstance(bit, str)
                and schema.is_ascii_c_identifier(bit)
                and bit not in owned
            ):
                errors.append(
                    f"{path}.bits: {bit} is not a bit of {reg.get('name')}"
                )
    if reg is not None and action == "write_hw_op" and reg.get("role") != "opcode":
        errors.append(
            f"{path}.register: {reg.get('name')} role is {reg.get('role')!r}, "
            "write_hw_op requires role 'opcode'"
        )
    if reg is not None and action == "write_descriptor" and reg.get("role") != "desc_offset":
        errors.append(
            f"{path}.register: {reg.get('name')} role is {reg.get('role')!r}, "
            "write_descriptor requires role 'desc_offset'"
        )
    if reg is not None and action == "wait_irq" and reg.get("role") != "irq_status":
        errors.append(
            f"{path}.register: {reg.get('name')} role is {reg.get('role')!r}, "
            "wait_irq requires role 'irq_status'"
        )
    if (
        reg is not None
        and action == "wait_irq"
        and reg.get("role") == "irq_status"
        and isinstance(step.get("bits"), list)
    ):
        missing = [b for b in schema.IRQ_BITS_REQUIRED if b not in step["bits"]]
        if missing:
            errors.append(
                f"{path}.bits: wait_irq must include {', '.join(missing)} "
                f"(all of {list(schema.IRQ_BITS_REQUIRED)}); an error "
                "completion would otherwise time out"
            )
    if reg is not None and action == "read_result":
        expected = RESULT_ROLE.get(step.get("result"))
        if expected is not None and reg.get("role") != expected:
            errors.append(
                f"{path}.register: {reg.get('name')} role is {reg.get('role')!r}, "
                f"read_result {step.get('result')} requires role {expected!r}"
            )
    if action in HW_OP_ACTIONS:
        hw_name = step.get("hw_op", HW_OP_PLACEHOLDER)
        if hw_name == HW_OP_PLACEHOLDER or "hw_op" not in step:
            return
        if (
            isinstance(hw_name, str)
            and schema.is_ascii_c_identifier(hw_name)
            and hw_name not in hw_ops
        ):
            errors.append(
                f"{path}.hw_op: unknown hardware operation {hw_name!r}"
            )


def _expanded_steps(document: dict, operation: dict) -> list:
    """Concrete steps for one operation. Placeholders are already rejected."""
    if "steps" in operation and "template" not in operation:
        steps = operation.get("steps")
        return steps if isinstance(steps, list) else []
    name = operation.get("template")
    body = _template_table(document).get(name) if isinstance(name, str) else None
    if not isinstance(body, dict) or not isinstance(body.get("steps"), list):
        return []
    op_hw = operation.get("hw_op")
    bound: list = []
    for step in body["steps"]:
        if not isinstance(step, dict):
            bound.append(step)
            continue
        copied = dict(step)
        if copied.get("action") in HW_OP_ACTIONS:
            specified = copied.get("hw_op", HW_OP_PLACEHOLDER)
            if "hw_op" not in copied or specified == HW_OP_PLACEHOLDER:
                if isinstance(op_hw, str):
                    copied["hw_op"] = op_hw
        bound.append(copied)
    return bound


def _is_start_step(step: Any, registers: dict[str, dict]) -> bool:
    """set_bits on the ctrl register that includes CTRL_START."""
    if not isinstance(step, dict) or step.get("action") != "set_bits":
        return False
    reg = registers.get(step.get("register"))
    bits = step.get("bits")
    return (
        reg is not None
        and reg.get("role") == "ctrl"
        and isinstance(bits, list)
        and "CTRL_START" in bits
    )


def _cross_operation_model(
    steps: list,
    path: str,
    errors: list[str],
    model: tuple[str | None, str | None],
    registers: dict[str, dict] | None = None,
) -> None:
    """Per-operation ordering rules that need the whole step list.

    Every operation reads exactly one ``status`` result, after completion.
    Descriptor or MSI operations also need one CTRL_START in the order
    write_descriptor -> START -> completion (wait_irq, or a poll).
    """
    registers = registers or {}
    submission, completion = model
    actions = [step.get("action") if isinstance(step, dict) else None for step in steps]
    waits = [index for index, action in enumerate(actions) if action == "wait_irq"]
    polls = [index for index, action in enumerate(actions) if action in POLL_ACTIONS]
    descriptors = [
        index for index, action in enumerate(actions) if action == "write_descriptor"
    ]
    kicks = [index for index, action in enumerate(actions) if action in HW_OP_ACTIONS]
    starts = [
        index for index, step in enumerate(steps) if _is_start_step(step, registers)
    ]
    statuses = [
        index
        for index, step in enumerate(steps)
        if isinstance(step, dict)
        and step.get("action") == "read_result"
        and step.get("result") == "status"
    ]
    descriptor_mode = submission == schema.SUBMISSION_DESCRIPTOR
    msi_mode = completion == schema.COMPLETION_MSI

    if msi_mode and len(waits) != 1:
        errors.append(
            f"{path}: completion {schema.COMPLETION_MSI!r} requires exactly one "
            f"wait_irq, found {len(waits)}"
        )
        return
    if msi_mode and kicks and waits[0] < kicks[0]:
        errors.append(f"{path}: wait_irq must follow the hw_op step")

    # Asynchronous models cannot observe completion without a completion step.
    completions = waits if msi_mode else polls
    if (descriptor_mode or msi_mode) and not completions:
        errors.append(
            f"{path}: {submission!r} submission with {completion!r} completion "
            "requires a completion step (wait_irq or poll) after CTRL_START"
        )

    if len(statuses) != 1:
        errors.append(
            f"{path}: exactly one read_result status is required, "
            f"found {len(statuses)}"
        )
    elif completions and statuses[0] < max(completions):
        errors.append(
            f"{path}: read_result status must follow the completion step "
            f"({'wait_irq' if msi_mode else 'poll'})"
        )

    if descriptor_mode or msi_mode:
        if len(starts) != 1:
            errors.append(
                f"{path}: exactly one set_bits CTRL_START on the ctrl register "
                f"is required, found {len(starts)}"
            )
        else:
            if descriptor_mode and descriptors and starts[0] < descriptors[0]:
                errors.append(
                    f"{path}: CTRL_START must follow write_descriptor "
                    "(order write_descriptor, START, completion)"
                )
            if completions and starts[0] > min(completions):
                errors.append(
                    f"{path}: CTRL_START must precede the completion step"
                )


def cross_validate(spec: dict, document: dict) -> list[str]:
    """Resolve recipe symbols against a hardware spec."""
    errors: list[str] = []
    if not isinstance(document, dict) or not isinstance(spec, dict):
        return errors
    registers = _registers(spec)
    hw_ops = _hw_ops(spec)
    model = _model(spec)

    for name, body in _template_table(document).items():
        if not isinstance(body, dict) or not isinstance(body.get("steps"), list):
            continue
        for index, step in enumerate(body["steps"]):
            _cross_step(
                step,
                f"templates.{name}.steps[{index}]",
                errors,
                registers,
                hw_ops,
                model,
            )

    lifecycle = document.get("lifecycle")
    if isinstance(lifecycle, dict):
        for name in LIFECYCLE_ORDER:
            steps = lifecycle.get(name)
            if not isinstance(steps, list):
                continue
            for index, step in enumerate(steps):
                _cross_step(
                    step,
                    f"lifecycle.{name}[{index}]",
                    errors,
                    registers,
                    hw_ops,
                    model,
                )

    operations = document.get("operations")
    if not isinstance(operations, list):
        return errors
    for index, operation in enumerate(operations):
        if not isinstance(operation, dict):
            continue
        path = f"operations[{index}]"
        logical = operation.get("logical_op")
        hw_name = operation.get("hw_op")
        if isinstance(hw_name, str) and schema.is_ascii_c_identifier(hw_name):
            hw = hw_ops.get(hw_name)
            if hw is None:
                errors.append(
                    f"{path}.hw_op: unknown hardware operation {hw_name!r}"
                )
            elif logical in schema.LOGICAL_OPS:
                kernel = hw.get("kernel")
                expected = schema.KERNEL_BY_LOGICAL[logical]
                if kernel is None:
                    errors.append(
                        f"{path}.hw_op: {hw_name} kernel is null and cannot "
                        "be advertised"
                    )
                elif kernel != expected:
                    errors.append(
                        f"{path}.hw_op: kernel {kernel!r} is incompatible with "
                        f"logical_op {logical!r} (expected {expected!r})"
                    )
        if "steps" in operation:
            steps = operation.get("steps")
            prefix = f"{path}.steps"
        else:
            steps = _expanded_steps(document, operation)
            prefix = f"{path}.template"
        if not isinstance(steps, list):
            continue
        for step_index, step in enumerate(steps):
            _cross_step(
                step,
                f"{prefix}[{step_index}]",
                errors,
                registers,
                hw_ops,
                model,
            )
        _cross_operation_model(steps, path, errors, model, registers)
    return errors


def load_and_validate(path: str | Path, spec: dict) -> dict:
    document = load_raw(path)
    errors = validate_document(document)
    errors.extend(cross_validate(spec, document))
    if errors:
        raise RecipeError(errors)
    return document


def _blank_step(op: str) -> dict[str, Any]:
    return {
        "op": op,
        "aux": None,
        "reg_offset": 0,
        "imm_or_opcode": 0,
        "bit_mask": 0,
        "max_iterations": 0,
    }


def _compile_steps(spec: dict, steps: list) -> list[dict]:
    registers = _registers(spec)
    hw_ops = _hw_ops(spec)
    compiled: list[dict] = []
    for step in steps:
        action = step["action"]
        if action == "end":
            compiled.append(_blank_step("end"))
            continue
        reg = registers[step["register"]]
        offset = schema.parse_int(reg["offset"], "offset")
        item = _blank_step(action)
        item["reg_offset"] = offset
        if action == "write_arg":
            item["aux"] = step["arg"]
        elif action == "write_imm":
            item["imm_or_opcode"] = schema.parse_int(step["value"], "value")
        elif action in HW_OP_ACTIONS:
            item["imm_or_opcode"] = schema.parse_int(
                hw_ops[step["hw_op"]]["code"], "code"
            )
            if action == "write_descriptor":
                item["bit_mask"] = schema.parse_int(step.get("flags", 0), "flags")
        elif action == "read_result":
            item["aux"] = step["result"]
            if step["result"] == "status":
                bits = reg.get("bits") or {}
                item["bit_mask"] = 1 << int(bits["STAT_DONE"])
                item["imm_or_opcode"] = 1 << int(bits["STAT_ERR"])
        elif action == "read_expect":
            mask = schema.parse_int(step["mask"], "mask")
            if step["expected"] == EXPECTED_DEFAULT:
                expected = schema.parse_int(reg["default"], "default") & mask
            else:
                expected = schema.parse_int(step["expected"], "expected")
            item["bit_mask"] = mask
            item["imm_or_opcode"] = expected
        elif action in BIT_ACTIONS:
            mask = 0
            for bit in step["bits"]:
                mask |= 1 << int(reg["bits"][bit])
            item["bit_mask"] = mask
            if action in POLL_ACTIONS:
                item["max_iterations"] = schema.parse_int(
                    step["max_iterations"], "max_iterations"
                )
            elif action == "wait_irq":
                item["max_iterations"] = schema.parse_int(
                    step["timeout_ms"], "timeout_ms"
                )
        compiled.append(item)
    return compiled


def compile_backend(spec: dict, document: dict) -> dict:
    """Resolve a validated recipe to numeric step records."""
    spec = schema.normalize(spec)
    errors = validate_document(document)
    errors.extend(cross_validate(spec, document))
    if errors:
        raise RecipeError(errors)
    pcie = spec["pcie"]
    offsets = [
        schema.parse_int(reg["offset"], "offset") for reg in spec["registers"]
    ]
    lifecycle = document["lifecycle"]
    operations = []
    for operation in sorted(document["operations"], key=lambda item: item["logical_op"]):
        hw = _hw_ops(spec)[operation["hw_op"]]
        operations.append({
            "logical_op": operation["logical_op"],
            "hw_op": operation["hw_op"],
            "hw_opcode": schema.parse_int(hw["code"], "code"),
            "steps": _compile_steps(spec, _expanded_steps(document, operation)),
        })
    return {
        "log_name": spec["qemu_device_name"],
        "device_node": document["device_node"],
        "vendor_id": schema.parse_int(pcie["vendor_id"], "vendor_id"),
        "device_id": schema.parse_int(pcie["device_id"], "device_id"),
        "bar0_min": (max(offsets) + 4) if offsets else 0,
        "backend_id": combined_id(spec, document),
        "probe": _compile_steps(spec, lifecycle["probe"]),
        "init": _compile_steps(spec, lifecycle["init"]),
        "reset": _compile_steps(spec, lifecycle["reset"]),
        "shutdown": _compile_steps(spec, lifecycle["shutdown"]),
        "operations": operations,
        "submission": schema.submission_mode(spec),
        "completion": schema.completion_mode(spec),
        "descriptor": schema.descriptor_info(spec),
        "bar2_reserved": dict(zip(("offset", "size"), schema.bar2_reserved_range(spec))),
        "irq": _irq_info(spec),
    }


def _irq_info(spec: dict) -> dict | None:
    if schema.completion_mode(spec) != schema.COMPLETION_MSI:
        return None
    reg = next(r for r in spec["registers"] if r.get("role") == "irq_status")
    bits = reg["bits"]
    return {
        "vector_count": schema.MSI_VECTORS,
        "status_offset": schema.parse_int(reg["offset"], "offset"),
        "done_mask": 1 << int(bits["IRQ_DONE"]),
        "err_mask": 1 << int(bits["IRQ_ERR"]),
    }


def _semantic_step(step: dict) -> dict:
    action = step["action"]
    item: dict[str, Any] = {"action": action}
    if action == "end":
        return item
    item["register"] = step["register"]
    if action == "write_arg":
        item["arg"] = step["arg"]
    elif action == "write_imm":
        item["value"] = schema.parse_int(step["value"], "value")
    elif action in HW_OP_ACTIONS:
        named = step.get("hw_op", HW_OP_PLACEHOLDER)
        if "hw_op" not in step or named == HW_OP_PLACEHOLDER:
            item["hw_op"] = HW_OP_PLACEHOLDER
        else:
            item["hw_op"] = named
        if action == "write_descriptor":
            item["flags"] = schema.parse_int(step.get("flags", 0), "flags")
    elif action in BIT_ACTIONS:
        item["bits"] = sorted(step["bits"])
        if action in POLL_ACTIONS:
            item["max_iterations"] = schema.parse_int(
                step["max_iterations"], "max_iterations"
            )
        elif action == "wait_irq":
            item["timeout_ms"] = schema.parse_int(step["timeout_ms"], "timeout_ms")
    elif action == "read_result":
        item["result"] = step["result"]
    elif action == "read_expect":
        item["mask"] = schema.parse_int(step["mask"], "mask")
        if step["expected"] == EXPECTED_DEFAULT:
            item["expected"] = EXPECTED_DEFAULT
        else:
            item["expected"] = schema.parse_int(step["expected"], "expected")
    return item


def _semantic_templates(document: dict) -> dict[str, list]:
    rendered: dict[str, list] = {}
    for name, body in _template_table(document).items():
        steps = body.get("steps") if isinstance(body, dict) else None
        if not isinstance(steps, list):
            rendered[name] = []
            continue
        rendered[name] = [_semantic_step(step) for step in steps]
    return rendered


def semantic_recipe(document: dict) -> dict:
    """Behavior-relevant recipe form. Prose and key order are excluded."""
    lifecycle = document["lifecycle"]
    operations = []
    for operation in document["operations"]:
        item: dict[str, Any] = {
            "logical_op": operation["logical_op"],
            "hw_op": operation["hw_op"],
        }
        if "template" in operation and "steps" not in operation:
            item["template"] = operation["template"]
        else:
            item["steps"] = [_semantic_step(step) for step in operation["steps"]]
        operations.append(item)
    operations.sort(key=lambda item: item["logical_op"])
    return {
        "schema_version": document["schema_version"],
        "profile_name": document["profile_name"],
        "device_node": document["device_node"],
        "templates": _semantic_templates(document),
        "lifecycle": {
            name: [_semantic_step(step) for step in lifecycle[name]]
            for name in LIFECYCLE_ORDER
        },
        "operations": operations,
    }


def profile_id(document: dict) -> str:
    return _hash_payload(semantic_recipe(document))


def combined_id(spec: dict, document: dict) -> str:
    return _hash_payload({
        "hardware": schema.semantic_contract(spec),
        "recipe": semantic_recipe(document),
    })
