"""Translate viaSocket action input schemas into JSON Schema Draft 2020-12."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from viasocket_devx.diagnostics import Diagnostic, SchemaAdapterError, _sort_diagnostics


_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*", re.ASCII)
_CONDITION_PREFIX = "context?.inputData?."


@dataclass(frozen=True)
class AdaptedSchema:
    """Generated JSON Schema and immutable non-fatal capability diagnostics."""

    schema: dict[str, object]
    diagnostics: tuple[Diagnostic, ...]

    def __post_init__(self) -> None:
        diagnostics = tuple(self.diagnostics)
        if any(not isinstance(item, Diagnostic) for item in diagnostics):
            raise TypeError("diagnostics must contain only Diagnostic instances")
        if any(item.category not in ("adapter", "capability") for item in diagnostics):
            raise ValueError("AdaptedSchema accepts only adapter or capability diagnostics")
        object.__setattr__(self, "diagnostics", _sort_diagnostics(diagnostics))


def _structural_error(code: str, message: str, path: tuple[str | int, ...]) -> SchemaAdapterError:
    return SchemaAdapterError((Diagnostic(
        category="adapter",
        code=code,
        severity="error",
        message=message,
        source_path=path,
        expected="a structurally valid viaSocket action input schema",
    ),))


def _capability(code: str, message: str, path: tuple[str | int, ...]) -> Diagnostic:
    return Diagnostic(
        category="capability",
        code=code,
        severity="warning",
        message=message,
        source_path=path,
        expected="a constraint that can be evaluated offline",
    )


def _optional_text(block: dict[str, object], key: str, source_path: tuple[str | int, ...]) -> str | None:
    value = block.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise _structural_error(
            "invalid_field_metadata",
            "Field metadata has an unexpected structure.",
            source_path + (key,),
        )
    return value


def _parse_visibility_condition(expression: object) -> tuple[tuple[str, ...], str] | None:
    """Parse only the approved path-equality subset; never interpret JavaScript."""
    if not isinstance(expression, str) or not expression.startswith(_CONDITION_PREFIX):
        return None

    position = len(_CONDITION_PREFIX)
    path: list[str] = []
    segment = _IDENTIFIER.match(expression, position)
    if segment is None:
        return None
    path.append(segment.group())
    position = segment.end()

    while expression.startswith("?.", position):
        position += 2
        segment = _IDENTIFIER.match(expression, position)
        if segment is None:
            return None
        path.append(segment.group())
        position = segment.end()

    while position < len(expression) and expression[position] in " \t":
        position += 1
    if not expression.startswith("===", position):
        return None
    position += 3
    while position < len(expression) and expression[position] in " \t":
        position += 1
    if position >= len(expression) or expression[position] not in ("'", '"'):
        return None
    quote = expression[position]
    position += 1

    literal_start = position
    while position < len(expression) and expression[position] != quote:
        if expression[position] in "\\\r\n":
            return None
        position += 1
    if position >= len(expression) or position + 1 != len(expression):
        return None
    return tuple(path), expression[literal_start:position]


@dataclass(frozen=True)
class _VisibilityRule:
    controller_path: tuple[str, ...]
    expected_value: str
    target_parent_path: tuple[str, ...]
    target_name: str
    source_path: tuple[str | int, ...]


def _visibility_rule_key(rule: _VisibilityRule) -> tuple[object, ...]:
    return (rule.controller_path, rule.expected_value, rule.target_parent_path, rule.target_name)


def _deduplicate_visibility_rules(rules: list[_VisibilityRule]) -> tuple[_VisibilityRule, ...]:
    unique = {_visibility_rule_key(rule): rule for rule in rules}
    return tuple(unique[key] for key in sorted(unique))


def _controller_path_resolves(schema: dict[str, object], path: tuple[str, ...]) -> bool:
    current: object = schema
    for index, segment in enumerate(path):
        if not isinstance(current, dict):
            return False
        properties = current.get("properties")
        if not isinstance(properties, dict) or segment not in properties:
            return False
        current = properties[segment]
        if index < len(path) - 1:
            if not isinstance(current, dict) or current.get("type") != "object":
                return False
    return True


def _controller_condition(path: tuple[str, ...], expected_value: str) -> dict[str, object]:
    """Build required object levels and a const leaf test for one controller path."""
    first = path[0]

    def path_schema(index: int) -> dict[str, object]:
        if index == len(path) - 1:
            return {"const": expected_value}
        child = path[index + 1]
        return {
            "type": "object",
            "required": [child],
            "properties": {child: path_schema(index + 1)},
        }

    return {
        "type": "object",
        "required": [first],
        "properties": {first: path_schema(0)},
    }


def _target_requirement(
    parent_path: tuple[str, ...],
    target_name: str,
    controller_path: tuple[str, ...],
) -> dict[str, object]:
    """Require each target group and its leaf, reusing groups guaranteed by the if path."""
    guaranteed_groups = {
        controller_path[:length]
        for length in range(1, len(controller_path))
    }
    output: dict[str, object] = {"type": "object"}
    current = output
    prefix: tuple[str, ...] = ()
    for segment in parent_path:
        prefix += (segment,)
        if prefix not in guaranteed_groups:
            current.setdefault("required", []).append(segment)
        child: dict[str, object] = {"type": "object"}
        current.setdefault("properties", {})[segment] = child
        current = child
    current.setdefault("required", []).append(target_name)
    return output


def _visibility_implication(rule: _VisibilityRule) -> dict[str, object]:
    return {
        "if": _controller_condition(rule.controller_path, rule.expected_value),
        "then": _target_requirement(rule.target_parent_path, rule.target_name, rule.controller_path),
    }


def _description(
    block: dict[str, object],
    source_path: tuple[str | int, ...],
    picker_hint: str | None,
) -> str:
    label = _optional_text(block, "label", source_path)
    help_text = _optional_text(block, "help", source_path) or _optional_text(block, "customHelp", source_path)
    date_format = _optional_text(block, "dateFormat", source_path)
    placeholder = _optional_text(block, "placeholder", source_path)
    condition = block.get("visibilityCondition")

    parts: list[str | None] = [label, help_text, picker_hint]
    if date_format:
        parts.append(f"Format: {date_format}.")
    if placeholder and block.get("type") not in ("dropdown", "multiselect", "boolean"):
        parts.append(f"Example: {placeholder}")
    if isinstance(condition, str) and condition:
        # Match the SDK's descriptive rendering only. This is not condition parsing or execution.
        prefix = "context?.inputData?."
        display_condition = condition.replace(prefix, "")
        parts.append(f"Only when: {display_condition}")
    return " — ".join(part for part in parts if part)


def _static_values(block: dict[str, object], source_path: tuple[str | int, ...]) -> list[object] | None:
    if block.get("enableSearchApi") or block.get("willDynamicFetchOptions"):
        return None
    options = block.get("options") or []
    if not isinstance(options, list):
        raise _structural_error(
            "invalid_options",
            "Field options have an unexpected structure.",
            source_path + ("options",),
        )
    values: list[object] = []
    for index, option in enumerate(options):
        if not isinstance(option, dict):
            raise _structural_error(
                "invalid_option",
                "A field option has an unexpected structure.",
                source_path + ("options", index),
            )
        value = option.get("value")
        if value is not None and value != "":
            values.append(value)
    return values or None


def _fields_generator_paths(value: object, path: tuple[str | int, ...]):
    """Yield fieldsGenerator metadata paths without traversing ordinary field data."""
    if isinstance(value, dict):
        if "fieldsGenerator" in value:
            yield path + ("fieldsGenerator",)
        for key, child in value.items():
            if key in {"fieldsGenerator", "options", "defaultValue", "value", "examples"}:
                continue
            yield from _fields_generator_paths(child, path + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _fields_generator_paths(child, path + (index,))


def adapt_action_schema(input_schema: object) -> AdaptedSchema:
    """Translate an extracted viaSocket ``input_schema`` without network access.

    Structural failures raise ``SchemaAdapterError`` and never expose a partial
    schema. Only the documented path-equality subset of visibility conditions is
    translated; arbitrary JavaScript is never evaluated.
    """
    if not isinstance(input_schema, dict):
        raise _structural_error("invalid_input_schema", "Action input schema must be an object.", ())

    steps = input_schema.get("steps")
    blocks = input_schema.get("blocks")
    if not isinstance(steps, dict):
        raise _structural_error("invalid_steps", "Action input schema steps must be an object.", ("steps",))
    if not isinstance(blocks, dict):
        raise _structural_error("invalid_blocks", "Action input schema blocks must be an object.", ("blocks",))
    if "root" not in steps:
        if input_schema == {"steps": {}, "blocks": {}, "inputFields": []}:
            return AdaptedSchema(schema={
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {},
            }, diagnostics=())
        raise _structural_error("missing_root", "Action input schema has no root step.", ("steps",))

    for parent, references in steps.items():
        if not isinstance(parent, str) or not isinstance(references, list):
            raise _structural_error("invalid_step", "A step has an unexpected structure.", ("steps",))
        for index, key in enumerate(references):
            if not isinstance(key, str):
                raise _structural_error("invalid_block_reference", "A step contains an invalid block reference.", ("steps", parent, index))
            if key not in blocks:
                raise _structural_error("missing_block", "A referenced block is missing.", ("steps", parent, index))
            if not isinstance(blocks[key], dict):
                raise _structural_error("invalid_block", "A referenced block must be an object.", ("blocks", key))
    for key, block in blocks.items():
        if not isinstance(key, str) or not isinstance(block, dict):
            raise _structural_error("invalid_block", "A block has an unexpected structure.", ("blocks",))
        if block.get("type") == "input groups" and key not in steps:
            raise _structural_error("missing_group_steps", "An input group has no child step list.", ("steps", key))

    diagnostics: list[Diagnostic] = []
    # viaSocket dynamically creates child field definitions at runtime. The
    # generated constraints cannot be known offline, so keep the translated
    # object open and report every metadata occurrence without executing code.
    for path in _fields_generator_paths(blocks, ("blocks",)):
        diagnostics.append(_capability(
            "dynamic_fields_unavailable",
            "Dynamically generated field constraints cannot be validated offline.",
            path,
        ))
    input_fields = input_schema.get("inputFields")
    if isinstance(input_fields, list):
        for path in _fields_generator_paths(input_fields, ("inputFields",)):
            diagnostics.append(_capability(
                "dynamic_fields_unavailable",
                "Dynamically generated field constraints cannot be validated offline.",
                path,
            ))
    visibility_rules: list[_VisibilityRule] = []
    active_groups: set[str] = set()

    def object_schema(
        parent: str,
        path: tuple[str | int, ...],
        json_path: tuple[str, ...],
    ) -> dict[str, object]:
        if parent in active_groups:
            raise _structural_error("cyclic_group", "Input groups contain a recursive reference.", path)
        active_groups.add(parent)
        properties: dict[str, object] = {}
        required: list[str] = []
        references = steps[parent]

        for index, key in enumerate(references):
            field_path = ("blocks", key)
            block = blocks[key]
            assert isinstance(block, dict)
            kind = block.get("type")
            if kind == "help":
                continue

            name = key.rsplit(".", 1)[-1]
            if name in properties:
                raise _structural_error(
                    "duplicate_property",
                    "Multiple source fields map to the same JSON Schema property.",
                    ("steps", parent, index),
                )

            condition_path = field_path + ("visibilityCondition",)
            conditional = "visibilityCondition" in block
            if conditional:
                parsed = _parse_visibility_condition(block.get("visibilityCondition"))
                if parsed is None:
                    diagnostics.append(_capability(
                        "visibility_condition_unsupported",
                        "Field visibility condition is outside the supported expression grammar.",
                        condition_path,
                    ))
                else:
                    controller_path, expected_value = parsed
                    visibility_rules.append(_VisibilityRule(
                        controller_path=controller_path,
                        expected_value=expected_value,
                        target_parent_path=json_path,
                        target_name=name,
                        source_path=condition_path,
                    ))

            picker_hint = "An id from the user's account, not a display name."
            description: str | None = None
            if kind in ("string", "markdown", "aifield", "date"):
                schema: dict[str, object] = {"type": "string"}
                description = _description(block, field_path, None)
            elif kind == "number":
                schema = {"type": "number"}
                description = _description(block, field_path, None)
            elif kind == "boolean":
                schema = {"type": "boolean"}
                description = _description(block, field_path, None)
            elif kind == "dropdown":
                values = _static_values(block, field_path)
                if values:
                    schema = {"enum": values}
                    description = _description(block, field_path, None)
                else:
                    schema = {"type": "string"}
                    description = _description(block, field_path, picker_hint)
                    diagnostics.append(_capability(
                        "dynamic_options_unavailable",
                        "Dropdown option membership cannot be validated offline.",
                        field_path + ("options",),
                    ))
            elif kind == "multiselect":
                values = _static_values(block, field_path)
                schema = {"type": "array", "items": {"enum": values} if values else {"type": "string"}}
                description = _description(block, field_path, None if values else picker_hint)
                if not values:
                    diagnostics.append(_capability(
                        "dynamic_options_unavailable",
                        "Multiselect option membership cannot be validated offline.",
                        field_path + ("options",),
                    ))
            elif kind == "dictionary":
                schema = {"type": "object", "additionalProperties": {"type": "string"}}
                description = _description(block, field_path, None)
            elif kind == "input groups":
                schema = object_schema(key, field_path, json_path + (name,))
                description = _description(block, field_path, None)
            else:
                schema = {}
                description = _description(block, field_path, None)
                diagnostics.append(_capability(
                    "unsupported_field_type",
                    "Field type is not supported for payload validation.",
                    field_path + ("type",),
                ))

            if description:
                schema["description"] = description
            properties[name] = schema
            if block.get("required") and not conditional:
                required.append(name)

        active_groups.remove(parent)
        output: dict[str, object] = {"type": "object", "properties": properties}
        if required:
            output["required"] = required
        return output

    generated: dict[str, object] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **object_schema("root", ("steps", "root"), ()),
    }
    conditions: list[dict[str, object]] = []
    for rule in _deduplicate_visibility_rules(visibility_rules):
        if not _controller_path_resolves(generated, rule.controller_path):
            diagnostics.append(_capability(
                "visibility_condition_unsupported",
                "Field visibility condition references a controller path that cannot be resolved.",
                rule.source_path,
            ))
            continue
        conditions.append(_visibility_implication(rule))
    if conditions:
        generated["allOf"] = conditions
    return AdaptedSchema(schema=generated, diagnostics=tuple(diagnostics))
