"""Behavioral tests for deterministic, validator-verified test generation."""

import json
from pathlib import Path

import pytest

from viasocket_devx.adapters.viasocket import adapt_action_schema
from viasocket_devx.diagnostics import Diagnostic
from viasocket_devx.generators import generate_test_cases
from viasocket_devx.validation import validate_payload


FIXTURE = Path(__file__).parent / "fixtures" / "viasocket" / "slack_send_message.json"
SLACK_CATALOG_FIXTURE = Path(__file__).parent / "fixtures" / "viasocket" / "slack_send_message_catalog.json"


def _find(result, *, description=None, code=None, path=None):
    return next(
        case for case in result.cases
        if (description is None or case.description == description)
        and (code is None or case.expected_diagnostic_code == code)
        and (path is None or case.field_path == path)
    )


def test_generation_is_deterministic_and_case_ids_are_stable():
    schema = {"type": "object", "properties": {"mode": {"enum": ["one", "two"]}}, "required": ["mode"]}
    first = generate_test_cases(schema, seed=13).to_dict()
    second = generate_test_cases(schema, seed=13).to_dict()
    assert first == second
    assert len({case["case_id"] for case in first["cases"]}) == len(first["cases"])


def test_seed_selects_deterministically_among_enum_candidates():
    schema = {"type": "object", "properties": {"mode": {"enum": ["one", "two", "three"]}}, "required": ["mode"]}
    first = generate_test_cases(schema, seed=1).cases[0].payload
    second = generate_test_cases(schema, seed=2).cases[0].payload
    assert first["mode"] != second["mode"]


def test_container_const_and_enum_payloads_do_not_alias_schema_or_serialized_data():
    schemas = [
        {"const": {"nested": {"items": [1, {"value": "const"}]}}},
        {"enum": [{"nested": {"items": [1, {"value": "enum"}]}}]},
    ]
    for schema in schemas:
        result = generate_test_cases(schema)
        case = _find(result, description="valid baseline")
        original = json.loads(json.dumps(schema))

        case.payload["nested"]["items"][1]["value"] = "changed in case"
        assert schema == original

        schema_value = schema["const"] if "const" in schema else schema["enum"][0]
        schema_container = schema_value["nested"]["items"][1]
        schema_container["value"] = "changed in schema"
        assert case.payload["nested"]["items"][1]["value"] == "changed in case"
        assert schema != original

        serialized = case.to_dict()
        serialized["payload"]["nested"]["items"].append("changed in dict")
        assert case.payload["nested"]["items"][-1] != "changed in dict"


def test_generated_cases_do_not_share_nested_const_containers():
    shared = {"nested": {"items": ["original"]}}
    schema = {
        "type": "object",
        "properties": {"left": {"const": shared}, "right": {"const": shared}},
        "required": ["left", "right"],
    }
    result = generate_test_cases(schema)
    baseline = _find(result, description="valid baseline")
    missing_right = _find(result, description="missing required property", path=("right",))

    baseline.payload["left"]["nested"]["items"].append("changed")
    assert baseline.payload["right"]["nested"]["items"] == ["original"]
    assert missing_right.payload["left"]["nested"]["items"] == ["original"]


def test_simple_object_has_validator_confirmed_valid_case():
    schema = {"type": "object", "properties": {"name": {"type": "string"}, "active": {"type": "boolean"}}, "required": ["name", "active"]}
    result = generate_test_cases(schema)
    case = _find(result, description="valid baseline")
    validated = validate_payload(case.payload, schema)
    assert case.expected_status == "valid"
    assert validated.status == "valid" and validated.is_complete


def test_capability_diagnostics_make_generated_case_incomplete():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    capability = Diagnostic("capability", "offline_limit", "warning", "A constraint is unavailable offline.", source_path=("source", "field"))
    result = generate_test_cases(schema, schema_diagnostics=[capability])
    case = _find(result, description="valid baseline")
    assert case.expected_status == "incomplete"
    assert validate_payload(case.payload, schema, schema_diagnostics=[capability]).status == "incomplete"


def test_required_type_boolean_integer_and_enum_mutations_are_isolated():
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "enabled": {"type": "boolean"},
            "color": {"enum": ["red", "blue"]},
        },
        "required": ["count", "enabled", "color"],
    }
    result = generate_test_cases(schema)
    for path, code, desc in [
        (("count",), "type", "incorrect primitive type"),
        (("enabled",), "type", "incorrect primitive type"),
        (("color",), "enum", "invalid enum value"),
        (("count",), "required", "missing required property"),
    ]:
        case = _find(result, description=desc, code=code, path=path)
        validation = validate_payload(case.payload, schema)
        assert case.expected_status == "invalid"
        assert sum(d.category == "payload" for d in validation.diagnostics) == 1
        assert validation.diagnostics[0].code == code


def test_nested_objects_and_simple_array_item_constraints():
    schema = {
        "type": "object",
        "properties": {
            "profile": {"type": "object", "properties": {"age": {"type": "integer"}}, "required": ["age"]},
            "tags": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string"}},
        },
        "required": ["profile", "tags"],
    }
    result = generate_test_cases(schema)
    case = _find(result, description="valid baseline")
    assert case.payload["profile"]["age"] == 0
    assert case.payload["tags"] and isinstance(case.payload["tags"][0], str)
    assert validate_payload(case.payload, schema).status == "valid"


def test_empty_arrays_are_considered_with_item_constraints():
    rejecting_items = generate_test_cases({"type": "array", "items": False})
    empty = _find(rejecting_items, description="valid baseline")
    assert empty.payload == []
    assert empty.expected_status == "valid"

    impossible_nonempty = generate_test_cases({"type": "array", "minItems": 1, "items": False})
    assert not any(case.expected_status == "valid" for case in impossible_nonempty.cases)
    assert impossible_nonempty.limitations

    max_zero = generate_test_cases({"type": "array", "maxItems": 0, "items": {"type": "string"}})
    assert _find(max_zero, description="valid baseline").payload == []

    optional_items = generate_test_cases({"type": "array", "items": {"type": "integer"}})
    assert _find(optional_items, description="valid baseline").payload == []


def test_slack_fixture_active_and_inactive_conditionals_and_missing_target():
    action = json.loads(FIXTURE.read_text())
    adapted = adapt_action_schema(action)
    result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics, seed=0)

    active = _find(result, description="active conditional")
    assert active.payload["destination"]["messageto"] == "channel"
    assert "channel_id" in active.payload["destination"]
    assert active.expected_status == "incomplete"  # dynamic options are a capability limitation
    assert validate_payload(active.payload, adapted.schema, schema_diagnostics=adapted.diagnostics).status == "incomplete"

    inactive = _find(result, description="inactive conditional")
    assert inactive.payload["destination"]["messageto"] == "user"
    assert "channel_id" not in inactive.payload["destination"]
    assert inactive.expected_status == "incomplete"

    missing = _find(result, description="missing conditional target", code="required", path=("destination", "channel_id"))
    assert missing.payload["destination"]["messageto"] == "channel"
    assert "channel_id" not in missing.payload["destination"]
    assert missing.expected_status == "invalid"


@pytest.mark.parametrize(("controller_value", "target"), [("user", "userId"), ("channel", "channel_id")])
def test_real_slack_double_quoted_condition_generation_is_deterministic(controller_value, target):
    action = json.loads(SLACK_CATALOG_FIXTURE.read_text(encoding="utf-8"))
    adapted = adapt_action_schema(action)
    selected_rule = next(
        rule for rule in adapted.schema["allOf"]
        if rule["if"].get("properties", {}).get("destination", {}).get("properties", {}).get("messageto", {}).get("const") == controller_value
    )
    target_capability = next(
        diagnostic for diagnostic in adapted.diagnostics
        if diagnostic.code == "dynamic_options_unavailable"
        and diagnostic.source_path == ("blocks", f"destination.{target}", "options")
    )
    # Keep the schema produced by adapting the real fixture, narrowed to this
    # one independent condition so the other mutually exclusive Slack modes do
    # not prevent a single-mode candidate.
    destination = adapted.schema["properties"]["destination"]
    focused = {
        "$schema": adapted.schema["$schema"],
        "type": "object",
        "properties": {
            "destination": {
                "type": "object",
                "properties": {
                    "messageto": destination["properties"]["messageto"],
                    target: destination["properties"][target],
                },
                "required": ["messageto"],
            }
        },
        "allOf": [selected_rule],
    }

    generated = generate_test_cases(focused, schema_diagnostics=(target_capability,), seed=7)
    repeated = generate_test_cases(focused, schema_diagnostics=(target_capability,), seed=7)
    assert generated.to_dict() == repeated.to_dict()

    inactive = _find(generated, description="inactive conditional", path=("destination", target))
    assert inactive.payload["destination"]["messageto"] != controller_value
    assert target not in inactive.payload["destination"]
    assert inactive.expected_status == "incomplete"
    inactive_validation = validate_payload(
        inactive.payload, focused, schema_diagnostics=(target_capability,)
    )
    assert inactive_validation.status == "incomplete"
    assert not [item for item in inactive_validation.diagnostics if item.category == "payload"]

    active = _find(generated, description="active conditional", path=("destination", target))
    assert active.payload["destination"]["messageto"] == controller_value
    assert target in active.payload["destination"]
    assert active.expected_status == "incomplete"
    active_validation = validate_payload(active.payload, focused, schema_diagnostics=(target_capability,))
    assert active_validation.status == "incomplete"
    assert not [item for item in active_validation.diagnostics if item.category == "payload"]

    missing = _find(
        generated,
        description="missing conditional target",
        code="required",
        path=("destination", target),
    )
    assert missing.payload["destination"]["messageto"] == controller_value
    assert target not in missing.payload["destination"]
    assert missing.expected_status == "invalid"
    missing_validation = validate_payload(missing.payload, focused, schema_diagnostics=(target_capability,))
    payload_diagnostics = [item for item in missing_validation.diagnostics if item.category == "payload"]
    assert len(payload_diagnostics) == 1
    assert payload_diagnostics[0].code == "required"
    assert payload_diagnostics[0].instance_path == ("destination",)
    assert not any(item.category == "payload" and item.code != "required" for item in missing_validation.diagnostics)


def test_nonmatching_optional_controller_does_not_activate_condition():
    action = {
        "steps": {"root": ["mode", "target"]},
        "blocks": {
            "mode": {"type": "string"},
            "target": {"type": "string", "visibilityCondition": "context?.inputData?.mode === 'on'"},
        },
    }
    adapted = adapt_action_schema(action)
    result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics)
    inactive = _find(result, description="inactive conditional")
    assert inactive.payload.get("mode") != "on"
    assert "target" not in inactive.payload
    assert inactive.expected_status == "valid"


def _single_condition_schema(controller_schema, *, controller_required=False, **root_keywords):
    schema = {
        "type": "object",
        "properties": {"mode": controller_schema, "target": {"type": "string"}},
        "allOf": [{
            "if": {"type": "object", "required": ["mode"], "properties": {"mode": {"const": "on"}}},
            "then": {"type": "object", "required": ["target"]},
        }],
        **root_keywords,
    }
    if controller_required:
        schema["required"] = ["mode"]
    return schema


def test_optional_singleton_enum_controller_falls_back_to_omission():
    schema = _single_condition_schema({"type": "string", "enum": ["on"]})
    result = generate_test_cases(schema)
    inactive = _find(result, description="inactive conditional")
    assert "mode" not in inactive.payload
    assert "target" not in inactive.payload
    assert inactive.expected_status == "valid"
    assert validate_payload(inactive.payload, schema).status == "valid"


def test_optional_singleton_const_controller_falls_back_to_omission():
    schema = _single_condition_schema({"type": "string", "const": "on"})
    result = generate_test_cases(schema)
    inactive = _find(result, description="inactive conditional")
    assert "mode" not in inactive.payload
    assert inactive.expected_status == "valid"
    assert validate_payload(inactive.payload, schema).status == "valid"


def test_required_singleton_enum_controller_is_not_omitted_for_inactive_case():
    schema = _single_condition_schema({"type": "string", "enum": ["on"]}, controller_required=True)
    result = generate_test_cases(schema)
    assert not any(case.description == "inactive conditional" for case in result.cases)
    for case in result.cases:
        if "mode" not in case.payload:
            assert case.expected_status == "invalid"
            assert case.expected_diagnostic_code == "required"


def test_optional_controller_omission_is_validated_against_other_constraints():
    schema = _single_condition_schema(
        {"type": "string", "enum": ["on"]},
        minProperties=1,
    )
    result = generate_test_cases(schema)
    assert _find(result, description="active conditional").expected_status == "valid"
    assert not any(case.description == "inactive conditional" for case in result.cases)


def _two_condition_action(*, conflicting=False):
    second_controller = "mode" if conflicting else "mode_two"
    second_expected = "off" if conflicting else "on"
    root_fields = ["mode", "target_one"]
    if not conflicting:
        root_fields.append(second_controller)
    root_fields.append("target_two")
    steps = {"root": root_fields}
    blocks = {
        "mode": {"type": "dropdown", "required": True, "options": [{"value": "on"}, {"value": "off"}]},
        "target_one": {"type": "string", "visibilityCondition": "context?.inputData?.mode === 'on'"},
        second_controller: {"type": "dropdown", "required": True, "options": [{"value": "on"}, {"value": "off"}]},
        "target_two": {"type": "string", "visibilityCondition": f"context?.inputData?.{second_controller} === '{second_expected}'"},
    }
    return {"steps": steps, "blocks": blocks}


def test_multiple_independent_conditions_activate_together_across_seeds():
    adapted = adapt_action_schema(_two_condition_action())
    for seed in range(6):
        result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics, seed=seed)
        active = _find(result, description="active conditional")
        assert active.expected_status == validate_payload(
            active.payload, adapted.schema, schema_diagnostics=adapted.diagnostics
        ).status
        assert active.payload["mode"] == "on"
        assert active.payload["mode_two"] == "on"
        assert "target_one" in active.payload and "target_two" in active.payload
        assert active.expected_status == "valid"


def test_incompatible_condition_assignments_are_limited_without_combined_case():
    adapted = adapt_action_schema(_two_condition_action(conflicting=True))
    result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics)
    assert any(item.code == "incompatible_condition_assignments" for item in result.limitations)
    assert not any(case.description == "active conditional" for case in result.cases)
    assert not any(case.expected_status == "valid" for case in result.cases)


def test_unsupported_standalone_and_nested_conditionals_are_reported_at_schema_paths():
    schema = {
        "type": "object",
        "properties": {"details": {"type": "object", "if": {"required": ["x"]}, "then": {"required": ["y"]}}},
        "if": {"required": ["mode"]},
        "then": {"required": ["target"]},
    }
    result = generate_test_cases(schema)
    paths = {limitation.schema_path for limitation in result.limitations if limitation.code == "unsupported_conditional"}
    assert ("if",) in paths
    assert ("properties", "details", "if") in paths


def test_condition_like_values_inside_const_and_examples_are_not_scanned():
    schema = {
        "const": {"if": {"required": ["x"]}, "then": {"required": ["y"]}},
        "enum": [{"if": {"required": ["enum_key"]}, "then": {"required": ["enum_target"]}}],
        "default": {"if": {"required": ["default_key"]}, "then": {"required": ["default_target"]}},
        "examples": [{"if": {"required": ["a"]}, "then": {"required": ["b"]}}],
    }
    result = generate_test_cases(schema)
    assert not any(item.code == "unsupported_conditional" for item in result.limitations)


def test_adapter_generated_condition_remains_supported():
    adapted = adapt_action_schema({
        "steps": {"root": ["mode", "target"]},
        "blocks": {
            "mode": {"type": "string"},
            "target": {"type": "string", "visibilityCondition": "context?.inputData?.mode === 'on'"},
        },
    })
    result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics)
    assert not any(item.code == "unsupported_conditional" for item in result.limitations)
    assert _find(result, description="active conditional").payload == {"mode": "on", "target": ""}


def test_nested_controllers_and_targets_generate_one_verified_active_case():
    adapted = adapt_action_schema({
        "steps": {
            "root": ["settings", "outputs"],
            "settings": ["settings.mode_a", "settings.mode_b"],
            "outputs": ["outputs.result_a", "outputs.result_b"],
        },
        "blocks": {
            "settings": {"type": "input groups"},
            "outputs": {"type": "input groups"},
            "settings.mode_a": {"type": "dropdown", "required": True, "options": [{"value": "on"}, {"value": "off"}]},
            "settings.mode_b": {"type": "dropdown", "required": True, "options": [{"value": "on"}, {"value": "off"}]},
            "outputs.result_a": {"type": "string", "visibilityCondition": "context?.inputData?.settings?.mode_a === 'on'"},
            "outputs.result_b": {"type": "string", "visibilityCondition": "context?.inputData?.settings?.mode_b === 'on'"},
        },
    })
    result = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics, seed=4)
    active = _find(result, description="active conditional")
    assert active.payload["settings"] == {"mode_a": "on", "mode_b": "on"}
    assert active.payload["outputs"] == {"result_a": "", "result_b": ""}
    assert active.expected_status == "valid"
    assert validate_payload(active.payload, adapted.schema, schema_diagnostics=adapted.diagnostics).status == "valid"


def test_arbitrary_combinator_and_references_are_reported_as_limitations():
    schema = {"type": "object", "properties": {"x": {"$ref": "#/$defs/value"}}, "$defs": {"value": {"type": "string"}}, "anyOf": [{"required": ["x"]}]}
    result = generate_test_cases(schema)
    codes = {item.code for item in result.limitations}
    assert "unsupported_reference" in codes
    assert "unsupported_combinator" in codes
    assert not any(case.expected_status == "valid" for case in result.cases)


def test_reference_limitations_use_actual_keyword_paths():
    schema = {
        "type": "object",
        "properties": {
            "ordinary": {"$ref": "#/$defs/value"},
            "dynamic": {"$dynamicRef": "#value"},
            "recursive": {"$recursiveRef": "#"},
        },
    }
    result = generate_test_cases(schema)
    paths = {item.schema_path for item in result.limitations if item.code == "unsupported_reference"}
    assert ("properties", "ordinary", "$ref") in paths
    assert ("properties", "dynamic", "$dynamicRef") in paths
    assert ("properties", "recursive", "$recursiveRef") in paths


def test_contains_and_other_unsupported_constraints_have_accurate_unique_paths():
    result = generate_test_cases({
        "type": "array",
        "contains": {"type": "string"},
        "uniqueItems": True,
        "multipleOf": 2,
    })
    contains = [item for item in result.limitations if item.schema_path == ("contains",)]
    assert len(contains) == 1
    assert contains[0].code == "unsupported_constraint"
    paths = {item.schema_path for item in result.limitations}
    assert ("uniqueItems",) in paths
    assert ("multipleOf",) in paths


def test_limitation_order_is_stable_and_distinct_keywords_are_preserved():
    schema = {"pattern": "x", "contains": {"format": "email"}, "multipleOf": 3}
    first = generate_test_cases(schema).to_dict()["limitations"]
    second = generate_test_cases(schema).to_dict()["limitations"]
    assert first == second
    assert len(first) == 5  # four unsupported keywords plus the bounded-search limitation


def test_no_verified_candidate_is_a_limitation_not_an_unsatisfiability_claim():
    result = generate_test_cases({"type": "string", "pattern": "^never-match-this-candidate$"})
    assert any(item.code == "no_verified_candidate" for item in result.limitations)
    assert any("does not prove" in item.message for item in result.limitations)


def test_unrelated_payload_errors_prevent_isolated_negative_case_emission():
    schema = {
        "type": "object",
        "properties": {"count": {"type": "integer"}, "name": {"type": "string", "pattern": "^never-match-this-candidate$"}},
        "required": ["count", "name"],
    }
    result = generate_test_cases(schema)
    assert not any(case.description == "incorrect primitive type" and case.field_path == ("count",) for case in result.cases)
    assert any(item.code == "no_verified_candidate" for item in result.limitations)
