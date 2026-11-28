"""Deterministic, bounded JSON Schema test-case generation.

Generated payloads are candidates, not proofs. Every emitted case is checked by
the package validator, and finite candidate search never claims unsatisfiability.
"""

from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from dataclasses import dataclass
from typing import Iterable, Literal

from viasocket_devx.diagnostics import Diagnostic
from viasocket_devx.validation import validate_payload


PathPart = str | int
Status = Literal["valid", "invalid", "incomplete"]

_UNSUPPORTED_SYNTHESIS_KEYWORDS = frozenset({
    "pattern", "format", "multipleOf", "uniqueItems", "contains",
    "patternProperties", "propertyNames", "dependentRequired",
    "dependentSchemas", "unevaluatedProperties", "unevaluatedItems",
    "additionalProperties", "contentSchema",
})


@dataclass(frozen=True)
class GeneratedTestCase:
    """One verified payload and the contract behavior it exercises."""

    case_id: str
    description: str
    payload: object
    expected_status: Status
    field_path: tuple[PathPart, ...] | None
    constraint: str
    expected_diagnostic_code: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "description": self.description,
            "payload": deepcopy(self.payload),
            "expected_status": self.expected_status,
            "field_path": list(self.field_path) if self.field_path is not None else None,
            "constraint": self.constraint,
            "expected_diagnostic_code": self.expected_diagnostic_code,
        }


@dataclass(frozen=True)
class GenerationLimitation:
    """A bounded synthesis limitation; it does not assert schema unsatisfiability."""

    code: str
    message: str
    schema_path: tuple[PathPart, ...] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.message,
            "schema_path": list(self.schema_path) if self.schema_path is not None else None,
        }


@dataclass(frozen=True)
class GenerationResult:
    """Deterministically ordered cases and explanations for work not synthesized."""

    cases: tuple[GeneratedTestCase, ...]
    limitations: tuple[GenerationLimitation, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "cases": [case.to_dict() for case in self.cases],
            "limitations": [limitation.to_dict() for limitation in self.limitations],
        }


@dataclass(frozen=True)
class _Conditional:
    controller: tuple[str, ...]
    value: str
    target: tuple[str, ...]
    schema_path: tuple[PathPart, ...]


class _NoCandidate(Exception):
    pass


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _pick(values: list[object], seed: int, path: tuple[PathPart, ...]) -> object:
    if not values:
        raise _NoCandidate
    digest = hashlib.sha256(f"{seed}:{_canonical(list(path))}".encode()).digest()
    return values[(seed + int.from_bytes(digest[:8], "big")) % len(values)]


def _at_path(root: dict[str, object], path: tuple[str, ...]) -> object:
    current: object = root
    for part in path:
        if not isinstance(current, dict) or part not in current:
            raise _NoCandidate
        current = current[part]
    return current


def _schema_at_instance_path(schema: object, path: tuple[str, ...]) -> object:
    current = schema
    for part in path:
        if not isinstance(current, dict):
            raise _NoCandidate
        properties = current.get("properties")
        if not isinstance(properties, dict) or part not in properties:
            raise _NoCandidate
        current = properties[part]
    return current


def _instance_path_is_required(schema: object, path: tuple[str, ...]) -> bool:
    """Check the direct object-level required declaration for a property path."""
    if not path:
        return False
    parent = schema
    for segment in path[:-1]:
        if not isinstance(parent, dict):
            return False
        properties = parent.get("properties")
        if not isinstance(properties, dict) or segment not in properties:
            return False
        parent = properties[segment]
    if not isinstance(parent, dict):
        return False
    required = parent.get("required", [])
    return isinstance(required, list) and path[-1] in required


def _set_path(root: dict[str, object], path: tuple[str, ...], value: object) -> None:
    current = root
    for part in path[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[path[-1]] = value


def _delete_path(root: dict[str, object], path: tuple[str, ...]) -> None:
    current: object = root
    for part in path[:-1]:
        if not isinstance(current, dict) or part not in current:
            return
        current = current[part]
    if isinstance(current, dict):
        current.pop(path[-1], None)


def _parse_adapter_if(node: object) -> tuple[tuple[str, ...], str] | None:
    """Recognize only viasocket.py's required-object-path + string const form."""
    if not isinstance(node, dict) or set(node) != {"type", "required", "properties"}:
        return None
    if node.get("type") != "object" or not isinstance(node.get("required"), list):
        return None
    required = node["required"]
    props = node.get("properties")
    if len(required) != 1 or not isinstance(required[0], str) or not isinstance(props, dict) or set(props) != {required[0]}:
        return None
    path = [required[0]]
    child: object = props[required[0]]
    while isinstance(child, dict) and set(child) == {"type", "required", "properties"}:
        if child.get("type") != "object" or not isinstance(child.get("required"), list):
            return None
        req, subprops = child["required"], child.get("properties")
        if len(req) != 1 or not isinstance(req[0], str) or not isinstance(subprops, dict) or set(subprops) != {req[0]}:
            return None
        path.append(req[0])
        child = subprops[req[0]]
    if isinstance(child, dict) and set(child) == {"const"} and isinstance(child["const"], str):
        return tuple(path), child["const"]
    return None


def _parse_adapter_then(node: object, controller: tuple[str, ...]) -> tuple[str, ...] | None:
    """Recognize the adapter's single nested target-required implication."""
    current = node
    path: list[str] = []
    guaranteed = {controller[:i] for i in range(1, len(controller))}
    while isinstance(current, dict) and current.get("type") == "object":
        allowed = {"type", "required", "properties"}
        if set(current) - allowed:
            return None
        required = current.get("required", [])
        properties = current.get("properties", {})
        if not isinstance(required, list) or not isinstance(properties, dict):
            return None
        required_names = set(required)
        if len(required_names) != len(required) or any(not isinstance(x, str) for x in required):
            return None
        candidates = sorted(properties)
        if not candidates:
            if len(required_names) != 1:
                return None
            leaf = next(iter(required_names))
            return tuple(path + [leaf])
        if len(candidates) != 1:
            return None
        name = candidates[0]
        if not isinstance(name, str):
            return None
        path.append(name)
        expected_required = set() if tuple(path) in guaranteed else {name}
        child = properties[name]
        if isinstance(child, dict) and child.get("type") == "object":
            if required_names != expected_required:
                return None
            current = child
            continue
        if required_names != expected_required:
            return None
        if not isinstance(child, dict):
            return None
        current = child
    return None


def _conditionals(schema: dict[str, object]) -> tuple[list[_Conditional], list[GenerationLimitation]]:
    all_of = schema.get("allOf")
    if all_of is None:
        return [], []
    if not isinstance(all_of, list):
        return [], [GenerationLimitation("unsupported_combinator", "Generator supports only adapter-shaped allOf conditionals.", ("allOf",))]
    rules: list[_Conditional] = []
    limits: list[GenerationLimitation] = []
    for index, entry in enumerate(all_of):
        path = ("allOf", index)
        if not isinstance(entry, dict) or set(entry) != {"if", "then"}:
            limits.append(GenerationLimitation("unsupported_combinator", "Generator supports only adapter-shaped if/then entries in root allOf.", path))
            continue
        parsed = _parse_adapter_if(entry["if"])
        target = _parse_adapter_then(entry["then"], parsed[0]) if parsed else None
        if parsed is None or target is None:
            # The schema-position scan reports unsupported if/then keywords at
            # their exact locations below.
            continue
        rules.append(_Conditional(parsed[0], parsed[1], target, path))
    return rules, limits


def _conditions_conflict(left: _Conditional, right: _Conditional) -> bool:
    """Whether both controller equalities cannot hold in one payload."""
    if left.controller == right.controller:
        return left.value != right.value
    shorter, longer = (left.controller, right.controller) if len(left.controller) < len(right.controller) else (right.controller, left.controller)
    return longer[:len(shorter)] == shorter


def _assign_path(root: dict[str, object], path: tuple[str, ...], value: object) -> None:
    """Assign a path while preserving sibling values already built for other rules."""
    current = root
    for part in path[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[path[-1]] = value


def _walk_schema(node: object, path: tuple[PathPart, ...] = ()):
    """Visit schema positions only, never data values such as const or enum."""
    if not isinstance(node, dict):
        return
    yield node, path
    for keyword in ("properties", "patternProperties", "dependentSchemas", "$defs", "definitions"):
        children = node.get(keyword)
        if isinstance(children, dict):
            for name, child in children.items():
                yield from _walk_schema(child, path + (keyword, name))
    for keyword in ("additionalProperties", "unevaluatedProperties", "propertyNames", "items", "contains", "not", "if", "then", "else", "contentSchema", "unevaluatedItems"):
        if keyword in node:
            yield from _walk_schema(node[keyword], path + (keyword,))
    for keyword in ("prefixItems", "allOf", "anyOf", "oneOf"):
        children = node.get(keyword)
        if isinstance(children, list):
            for index, child in enumerate(children):
                yield from _walk_schema(child, path + (keyword, index))


def _candidate(node: object, seed: int, path: tuple[PathPart, ...], limitations: list[GenerationLimitation], depth: int = 0) -> object:
    if depth > 16:
        limitations.append(GenerationLimitation("candidate_depth_limit", "Candidate nesting exceeded the generator's bounded depth.", path))
        raise _NoCandidate
    if node is True:
        return None
    if node is False or not isinstance(node, dict):
        limitations.append(GenerationLimitation("no_candidate", "No bounded candidate could be synthesized for this schema position.", path))
        raise _NoCandidate
    if "$ref" in node or "$dynamicRef" in node or "$recursiveRef" in node:
        raise _NoCandidate
    if "const" in node:
        return deepcopy(node["const"])
    if isinstance(node.get("enum"), list) and node["enum"]:
        return deepcopy(_pick(list(node["enum"]), seed, path + ("enum",)))

    type_value = node.get("type")
    if isinstance(type_value, list):
        choices = sorted((item for item in type_value if isinstance(item, str)))
        type_value = _pick(choices, seed, path + ("type",)) if choices else None
    if type_value == "object" or "properties" in node or "required" in node:
        props = node.get("properties", {})
        if not isinstance(props, dict):
            raise _NoCandidate
        required = node.get("required", [])
        if not isinstance(required, list):
            raise _NoCandidate
        output: dict[str, object] = {}
        names = sorted(set(required))
        # Additional properties are not synthesized unless minProperties requires them.
        minimum = node.get("minProperties", len(names))
        if isinstance(minimum, int) and not isinstance(minimum, bool):
            names.extend(name for name in sorted(props) if name not in names and len(names) < minimum)
        for name in names:
            if name not in props or not isinstance(name, str):
                limitations.append(GenerationLimitation("missing_property_schema", "A required property has no synthesizable property schema.", path + ("required",)))
                raise _NoCandidate
            output[name] = _candidate(props[name], seed, path + ("properties", name), limitations, depth + 1)
        return output
    if type_value == "array" or "items" in node or "prefixItems" in node:
        minimum = node.get("minItems", 0)
        minimum = minimum if isinstance(minimum, int) and not isinstance(minimum, bool) else 0
        maximum = node.get("maxItems")
        # Start at the smallest permitted size. Empty arrays are valid whenever
        # minItems is zero, including when every item schema rejects values.
        count = minimum
        if isinstance(maximum, int) and count > maximum:
            limitations.append(GenerationLimitation("conflicting_array_bounds", "Array length bounds leave no candidate at the requested size.", path))
            raise _NoCandidate
        output: list[object] = []
        prefixes = node.get("prefixItems", [])
        for index in range(count):
            child = prefixes[index] if isinstance(prefixes, list) and index < len(prefixes) else node.get("items", True)
            output.append(_candidate(child, seed, path + ("items", index), limitations, depth + 1))
        return output

    if type_value == "string":
        minimum = node.get("minLength", 0)
        maximum = node.get("maxLength")
        minimum = minimum if isinstance(minimum, int) and not isinstance(minimum, bool) else 0
        maximum = maximum if isinstance(maximum, int) and not isinstance(maximum, bool) else None
        if maximum is not None and minimum > maximum:
            limitations.append(GenerationLimitation("conflicting_string_bounds", "String length bounds leave no candidate.", path))
            raise _NoCandidate
        length = min(max(minimum, 0), maximum if maximum is not None else max(minimum, 7), 256)
        return "x" * length
    if type_value == "integer":
        lower = node.get("minimum", node.get("exclusiveMinimum", 0))
        value = math.floor(lower) if isinstance(lower, (int, float)) and not isinstance(lower, bool) else 0
        if "minimum" in node and isinstance(lower, (int, float)):
            value = math.ceil(lower)
        if "exclusiveMinimum" in node and isinstance(lower, (int, float)):
            value = math.floor(lower) + 1
        upper = node.get("maximum", node.get("exclusiveMaximum"))
        if isinstance(upper, (int, float)) and value > upper:
            value = math.ceil(upper) - 1 if "exclusiveMaximum" in node else math.floor(upper)
        return value
    if type_value == "number":
        lower = node.get("minimum", node.get("exclusiveMinimum", 0))
        value = float(lower) if isinstance(lower, (int, float)) and not isinstance(lower, bool) else 0.0
        if "exclusiveMinimum" in node and isinstance(lower, (int, float)):
            value = float(lower) + 1.0
        upper = node.get("maximum", node.get("exclusiveMaximum"))
        if isinstance(upper, (int, float)) and value > upper:
            value = float(upper) - (1.0 if "exclusiveMaximum" in node else 0.0)
        return value
    if type_value == "boolean":
        return bool(_pick([False, True], seed, path))
    if type_value == "null":
        return None
    # Untyped, unconstrained schemas have null as a deterministic valid candidate.
    if not node:
        return None
    limitations.append(GenerationLimitation("unsupported_constraint", "Generator cannot synthesize a candidate for all constraints at this schema position.", path))
    raise _NoCandidate


def _case_id(schema_fingerprint: str, seed: int, kind: str, path: tuple[PathPart, ...] | None, payload: object, code: str | None) -> str:
    identity = {"schema": schema_fingerprint, "seed": seed, "kind": kind, "path": path, "payload": payload, "code": code}
    return "case-" + hashlib.sha256(_canonical(identity).encode("utf-8")).hexdigest()[:20]


def generate_test_cases(
    schema: dict[str, object],
    *,
    schema_diagnostics: Iterable[Diagnostic] = (),
    seed: int = 0,
) -> GenerationResult:
    """Generate deterministic candidate and single-mutation cases for a schema.

    The generator is deliberately not a JSON Schema solver. All status values are
    outcomes returned by :func:`validate_payload`; limitations describe bounded
    synthesis gaps and never claim that a schema is unsatisfiable.
    """
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise TypeError("seed must be an integer")
    supplied = tuple(schema_diagnostics)
    # Validate the document and diagnostic inputs even when bounded synthesis
    # cannot produce any candidate.
    validate_payload({}, schema, schema_diagnostics=supplied)
    fingerprint = hashlib.sha256(_canonical(schema).encode("utf-8")).hexdigest()
    limitations: list[GenerationLimitation] = []
    rules, condition_limits = _conditionals(schema)
    limitations.extend(condition_limits)
    supported_condition_paths = {
        rule.schema_path + (keyword,)
        for rule in rules
        for keyword in ("if", "then")
    }

    for node, path in _walk_schema(schema):
        for keyword in _UNSUPPORTED_SYNTHESIS_KEYWORDS.intersection(node):
            limitations.append(GenerationLimitation(
                "unsupported_constraint",
                f"Generator does not synthesize {keyword} constraints; candidates are still checked by the validator.",
                path + (keyword,),
            ))
        for ref in ("$ref", "$dynamicRef", "$recursiveRef"):
            if ref in node:
                limitations.append(GenerationLimitation("unsupported_reference", "Generator does not expand schema references.", path + (ref,)))
        if "if" in node and path + ("if",) not in supported_condition_paths:
            limitations.append(GenerationLimitation(
                "unsupported_conditional",
                "Generator does not synthesize arbitrary if/then conditionals.",
                path + ("if",),
            ))
        else:
            for keyword in ("then", "else"):
                keyword_path = path + (keyword,)
                if keyword in node and keyword_path not in supported_condition_paths and "if" not in node:
                    limitations.append(GenerationLimitation(
                        "unsupported_conditional",
                        f"Generator does not synthesize standalone {keyword} conditionals.",
                        keyword_path,
                    ))
        for combinator in ("anyOf", "oneOf", "not"):
            if combinator in node:
                # root adapter allOf/if/then is handled separately below.
                limitations.append(GenerationLimitation("unsupported_combinator", f"Generator does not synthesize {combinator} constraints.", path + (combinator,)))
        if "allOf" in node and node is not schema:
            limitations.append(GenerationLimitation("unsupported_combinator", "Generator supports only adapter-shaped root allOf conditionals.", path + ("allOf",)))

    conflicts: set[tuple[int, int]] = set()
    for left_index, left in enumerate(rules):
        for right_index in range(left_index + 1, len(rules)):
            if _conditions_conflict(left, rules[right_index]):
                conflicts.add((left_index, right_index))
                limitations.append(GenerationLimitation(
                    "incompatible_condition_assignments",
                    "These controller equalities cannot be activated together; no combined conditional candidate was emitted.",
                    rules[right_index].schema_path,
                ))

    def build_conditional_payload(active_indexes: set[int], base: dict[str, object]) -> dict[str, object] | None:
        payload = deepcopy(base)
        for index in sorted(active_indexes):
            rule = rules[index]
            _assign_path(payload, rule.controller, rule.value)
        for index in sorted(active_indexes):
            rule = rules[index]
            try:
                target_schema = _schema_at_instance_path(schema, rule.target)
                target_value = _candidate(target_schema, seed, ("properties",) + rule.target, limitations)
            except _NoCandidate:
                return None
            _assign_path(payload, rule.target, target_value)
        for index in sorted(active_indexes):
            rule = rules[index]
            try:
                active_value = _at_path(payload, rule.controller)
            except _NoCandidate:
                active_value = None
            if active_value != rule.value:
                limitations.append(GenerationLimitation(
                    "conditional_assignment_conflict",
                    "Generated target data conflicts with its controller equality; no active case was emitted.",
                    rule.schema_path,
                ))
                return None
        return payload

    # Candidate builders emit required fields. Add each recognized conditional
    # target only in an active-branch candidate, then ask the validator.
    candidate_ready = False
    try:
        baseline = _candidate(schema, seed, (), limitations)
        candidate_ready = True
    except _NoCandidate:
        baseline = None
    cases: list[GeneratedTestCase] = []
    if candidate_ready:
        # Drop adapter conditional targets, since they are not unconditional.
        if isinstance(baseline, dict):
            for rule in rules:
                _delete_path(baseline, rule.target)

        candidates: list[tuple[str, object, tuple[PathPart, ...] | None, str]] = []
        if not rules:
            candidates.append(("valid baseline", baseline, None, "baseline"))
        elif isinstance(baseline, dict):
            # A combined candidate activates every recognized independent rule.
            # If controller equalities conflict, skip conditional candidates and
            # retain the explicit limitation rather than guessing a combination.
            if not conflicts:
                active_set = set(range(len(rules)))
                active = build_conditional_payload(active_set, baseline)
                if active is not None:
                    candidates.append(("active conditional", active, rules[0].target, "conditional-active"))

                # Keep every other rule active while exercising one inactive
                # branch, preserving required targets for independent conditions.
                for inactive_index, rule in enumerate(rules):
                    selected = set(range(len(rules))) - {inactive_index}
                    inactive = build_conditional_payload(selected, baseline)
                    if inactive is None:
                        continue
                    try:
                        controller_schema = _schema_at_instance_path(schema, rule.controller)
                    except _NoCandidate:
                        continue
                    alternatives: list[object] = []
                    if isinstance(controller_schema, dict):
                        if isinstance(controller_schema.get("enum"), list):
                            alternatives.extend(value for value in controller_schema["enum"] if value != rule.value)
                        if "const" in controller_schema and controller_schema["const"] != rule.value:
                            alternatives.append(controller_schema["const"])
                        if controller_schema.get("type") == "string":
                            alternatives.extend(value for value in ("", "example", "x") if value != rule.value)
                    # Try deterministic nonmatching candidates first. Some broad
                    # string candidates may conflict with enum/const constraints,
                    # so validate each before deciding whether omission is needed.
                    chosen: dict[str, object] | None = None
                    if alternatives:
                        first = _pick(alternatives, seed, rule.controller)
                        start = alternatives.index(first)
                        ordered_alternatives = alternatives[start:] + alternatives[:start]
                        for alternative in ordered_alternatives:
                            attempt = deepcopy(inactive)
                            _assign_path(attempt, rule.controller, alternative)
                            if _at_path(attempt, rule.controller) == rule.value:
                                continue
                            checked = validate_payload(attempt, schema, schema_diagnostics=supplied)
                            if not any(item.category == "payload" for item in checked.diagnostics):
                                chosen = attempt
                                break
                    if chosen is None and not _instance_path_is_required(schema, rule.controller):
                        omitted = deepcopy(inactive)
                        _delete_path(omitted, rule.controller)
                        checked = validate_payload(omitted, schema, schema_diagnostics=supplied)
                        if not any(item.category == "payload" for item in checked.diagnostics):
                            chosen = omitted
                    if chosen is not None:
                        candidates.append(("inactive conditional", chosen, rule.target, "conditional-inactive"))

        verified: list[tuple[dict[str, object], str]] = []
        for description, payload, field_path, kind in candidates:
            result = validate_payload(payload, schema, schema_diagnostics=supplied)
            status = result.status
            if status in ("valid", "incomplete"):
                cases.append(GeneratedTestCase(
                    case_id=_case_id(fingerprint, seed, kind, field_path, payload, None),
                    description=description,
                    payload=payload,
                    expected_status=status,
                    field_path=field_path,
                    constraint="Satisfies the generated schema candidate constraints.",
                ))
                if not any(item.category == "payload" for item in result.diagnostics):
                    verified.append((payload, description))
        if not verified:
            limitations.append(GenerationLimitation("no_verified_candidate", "Finite candidate search found no payload without known validation errors; this does not prove the schema is unsatisfiable."))
        elif isinstance(verified[0][0], dict):
            # Generate isolated mutations from a verified candidate.
            source, _ = verified[0]
            property_nodes = [(node, path) for node, path in _walk_schema(schema) if "properties" in node and isinstance(node.get("properties"), dict)]
            mutations: list[tuple[str, tuple[str, ...], str, object]] = []
            for object_node, object_path in property_nodes:
                properties = object_node.get("properties", {})
                required = object_node.get("required", [])
                if not isinstance(required, list):
                    continue
                for name in required:
                    if isinstance(name, str):
                        instance_path = tuple(str(x) for x in object_path if x != "properties") + (name,)
                        mutations.append(("missing required property", instance_path, "required", _MISSING))
                for name, prop_schema in properties.items():
                    if not isinstance(name, str) or not isinstance(prop_schema, dict):
                        continue
                    instance_path = tuple(str(x) for x in object_path if x != "properties") + (name,)
                    ptype = prop_schema.get("type")
                    if ptype in ("string", "number", "integer", "boolean", "array", "object", "null"):
                        wrong = {"string": 7, "number": "wrong", "integer": True, "boolean": "wrong", "array": {}, "object": [], "null": "wrong"}[ptype]
                        mutations.append(("incorrect primitive type", instance_path, "type", wrong))
                    if isinstance(prop_schema.get("enum"), list):
                        enum = prop_schema["enum"]
                        enum_type = prop_schema.get("type")
                        invalid_value: object = "__devx_invalid_enum__"
                        if enum_type == "integer":
                            invalid_value = 2**53
                            while invalid_value in enum:
                                invalid_value += 1
                        elif enum_type == "number":
                            invalid_value = 1.23456789e99
                            while invalid_value in enum:
                                invalid_value += 1
                        elif enum_type == "boolean":
                            invalid_value = not any(value is True for value in enum)
                            if invalid_value in enum:
                                invalid_value = not invalid_value
                        elif enum_type == "array":
                            invalid_value = ["__devx_invalid_enum__"]
                        elif enum_type == "object":
                            invalid_value = {"__devx_invalid_enum__": True}
                        elif enum_type == "null":
                            invalid_value = "__devx_invalid_enum__"
                        while invalid_value in enum:
                            invalid_value = f"{invalid_value}_"
                        mutations.append(("invalid enum value", instance_path, "enum", invalid_value))

            for rule in rules:
                mutations.append(("missing conditional target", rule.target, "required", _MISSING))
            seen_mutations: set[tuple[object, ...]] = set()
            for title, instance_path, code, value in mutations:
                signature = (title, instance_path, code)
                if signature in seen_mutations:
                    continue
                seen_mutations.add(signature)
                mutated = json.loads(_canonical(source))
                if code == "required" and value is _MISSING:
                    _delete_path(mutated, instance_path)
                    # For ordinary required properties this removes the field;
                    # conditional-required tests must ensure their controller is active.
                    matching_rule = next((rule for rule in rules if rule.target == instance_path and title == "missing conditional target"), None)
                    if matching_rule:
                        _set_path(mutated, matching_rule.controller, matching_rule.value)
                else:
                    _set_path(mutated, instance_path, value)
                result = validate_payload(mutated, schema, schema_diagnostics=supplied)
                payload_diags = [d for d in result.diagnostics if d.category == "payload"]
                if len(payload_diags) != 1 or payload_diags[0].code != code:
                    continue
                expected_path = instance_path[:-1] if code == "required" else instance_path
                if payload_diags[0].instance_path != expected_path:
                    continue
                cases.append(GeneratedTestCase(
                    case_id=_case_id(fingerprint, seed, title, instance_path, mutated, code),
                    description=title,
                    payload=mutated,
                    expected_status=result.status,
                    field_path=instance_path,
                    constraint=f"Intentionally violates the {code} constraint.",
                    expected_diagnostic_code=code,
                ))

    # Stable case order independent of traversal/container insertion order.
    def path_key(path: tuple[PathPart, ...] | None) -> tuple[tuple[int, str | int], ...]:
        return tuple((0, part) if isinstance(part, str) else (1, part) for part in (path or ()))

    cases.sort(key=lambda item: (path_key(item.field_path), item.expected_diagnostic_code or "", item.description, item.case_id))
    unique_limits = {(item.code, item.schema_path, item.message): item for item in limitations}
    ordered_limits = tuple(unique_limits[key] for key in sorted(unique_limits, key=lambda x: (path_key(x[1]), x[0], x[2])))
    return GenerationResult(tuple(cases), ordered_limits)


_MISSING = object()
