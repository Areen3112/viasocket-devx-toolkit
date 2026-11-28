"""Adapter tests based on the viaSocket 0.5.0 SDK and labelled synthetic schemas."""

import json
from pathlib import Path

import pytest

from viasocket_devx.adapters.viasocket import (
    AdaptedSchema,
    _VisibilityRule,
    _deduplicate_visibility_rules,
    _visibility_implication,
    adapt_action_schema,
)
from viasocket_devx.diagnostics import SchemaAdapterError
from viasocket_devx.generators import generate_test_cases
from viasocket_devx.validation import validate_payload


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "viasocket" / "slack_send_message.json"
HUBSPOT_DYNAMIC_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "viasocket" / "hubspot_create_contact_dynamic_fields.json"
EMPTY_INPUT_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "viasocket" / "viasocket_empty_input_schema.json"
SLACK_CATALOG_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "viasocket" / "slack_send_message_catalog.json"


def load_slack_fixture():
    """The SDK test's trimmed Slack Send Message schema; not the complete live schema."""
    return json.loads(FIXTURE_PATH.read_text())


def test_sdk_slack_fixture_translation_and_nested_group():
    adapted = adapt_action_schema(load_slack_fixture())

    assert isinstance(adapted, AdaptedSchema)
    assert adapted.schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert adapted.schema["type"] == "object"
    assert adapted.schema["required"] == ["text"]
    assert list(adapted.schema["properties"]) == ["destination", "text"]

    destination = adapted.schema["properties"]["destination"]
    assert destination["description"] == "Destination"
    assert destination["required"] == ["messageto"]
    assert destination["properties"]["messageto"] == {
        "enum": ["channel", "user"],
        "description": "Send Message To",
    }
    assert destination["properties"]["channel_id"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": "Channels — An id from the user's account, not a display name. — Only when: destination?.messageto === 'channel'",
    }
    assert adapted.schema["properties"]["text"] == {
        "type": "string",
        "description": "Message — Example: Hello",
    }
    assert "help_note" not in adapted.schema["properties"]

    assert [item.code for item in adapted.diagnostics] == ["dynamic_options_unavailable"]
    assert adapted.diagnostics[0].source_path == ("blocks", "destination.channel_id", "options")
    assert "channel_id" not in destination["required"]
    assert adapted.schema["allOf"] == [{
        "if": {
            "type": "object",
            "required": ["destination"],
            "properties": {
                "destination": {
                    "type": "object",
                    "required": ["messageto"],
                    "properties": {"messageto": {"const": "channel"}},
                }
            },
        },
        "then": {
            "type": "object",
            "properties": {
                "destination": {"type": "object", "required": ["channel_id"]}
            },
        },
    }]


def test_adapted_schema_is_accepted_by_generic_validator():
    adapted = adapt_action_schema(load_slack_fixture())
    result = validate_payload(
        {"destination": {"messageto": "channel", "channel_id": ["C123"]}, "text": "hello"},
        adapted.schema,
        schema_diagnostics=adapted.diagnostics,
    )

    assert result.status == "incomplete"
    assert result.is_valid is False
    assert result.is_complete is False
    assert not [item for item in result.diagnostics if item.category == "payload"]


@pytest.mark.parametrize(
    ("literal", "target", "expected_path"),
    [
        ('"user"', "userId", ("blocks", "destination.userId", "visibilityCondition")),
        ('"channel"', "channel_id", ("blocks", "destination.channel_id", "visibilityCondition")),
    ],
)
def test_real_slack_double_quoted_conditions_translate_and_validate(literal, target, expected_path):
    source = json.loads(SLACK_CATALOG_FIXTURE_PATH.read_text(encoding="utf-8"))
    adapted = adapt_action_schema(source)
    expression = f'context?.inputData?.destination?.messageto === {literal}'
    block_key = "userId" if target == "userId" else "channel_id"
    assert source["blocks"][f"destination.{block_key}"]["visibilityCondition"] == expression

    condition = next(
        rule for rule in adapted.schema["allOf"]
        if rule["if"]["properties"]["destination"]["properties"]["messageto"]["const"] == literal[1:-1]
    )
    assert condition["if"]["properties"]["destination"]["properties"]["messageto"] == {
        "const": literal[1:-1]
    }
    assert condition["then"]["properties"]["destination"]["required"] == [target]
    assert expected_path not in [
        item.source_path for item in adapted.diagnostics
        if item.code == "visibility_condition_unsupported"
    ]

    cases = [
        ({}, True, "controller object missing"),
        ({"destination": {}}, False, "controller property missing"),
        ({"destination": {"messageto": None}}, False, "controller property null"),
        ({"destination": {
            "messageto": "channel" if literal == '"user"' else "user",
            "channel_id" if literal == '"user"' else "userId": ["other target"],
        }}, True, "nonmatching string"),
        ({"destination": {"messageto": literal[1:-1], target: ["ID"]}}, True, "matching target present"),
        ({"destination": {"messageto": literal[1:-1]}}, False, "matching target missing"),
    ]
    for payload, valid, description in cases:
        result = validate_payload(payload, adapted.schema)
        payload_errors = [item for item in result.diagnostics if item.category == "payload"]
        if description == "controller property missing":
            assert [item.code for item in payload_errors] == ["required"]
            assert payload_errors[0].instance_path == ("destination",)
        elif description == "controller property null":
            assert [item.code for item in payload_errors] == ["enum"]
            assert all(item.instance_path == ("destination", "messageto") for item in payload_errors)
        elif description == "matching target missing":
            assert [item.code for item in payload_errors] == ["required"]
            assert payload_errors[0].instance_path == ("destination",)
        else:
            assert not payload_errors, description
        assert (not payload_errors) is valid, description


def test_real_slack_single_quoted_conditions_remain_supported_and_others_diagnosed():
    source = json.loads(SLACK_CATALOG_FIXTURE_PATH.read_text(encoding="utf-8"))
    adapted = adapt_action_schema(source)
    rules = adapted.schema["allOf"]
    controller_values = {
        rule["if"].get("properties", {}).get("destination", {}).get("properties", {}).get("messageto", {}).get("const")
        for rule in rules
        if "destination" in rule["if"].get("properties", {})
    }
    assert controller_values == {"channel", "thread", "user"}
    assert any(rule["if"].get("properties", {}).get("schedule_type", {}).get("const") == "datetime" for rule in rules)
    assert any(rule["if"].get("properties", {}).get("schedule_type", {}).get("const") == "delay" for rule in rules)
    unsupported_paths = {
        item.source_path for item in adapted.diagnostics
        if item.code == "visibility_condition_unsupported"
    }
    assert unsupported_paths == {
        ("blocks", "bot_details.emoji", "visibilityCondition"),
        ("blocks", "bot_details.url", "visibilityCondition"),
        ("blocks", "destination.reply_broadcast", "visibilityCondition"),
        ("blocks", "destination.tagged_users", "visibilityCondition"),
        ("blocks", "destination.thread_ts", "visibilityCondition"),
        ("blocks", "markdown_content", "visibilityCondition"),
    }


def test_hubspot_create_contact_dynamic_fields_are_reported_without_fabrication():
    """Trimmed official catalog input_schema, retrieved 2026-11-28.

    Source: https://plug-service.viasocket.com/api/v1/plugins/rowqfz6bv/actions
    Action: HubSpot Create Contact (rowgih4a5txt). The SDK's fieldsGenerator
    JavaScript is retained as source metadata and is never executed.
    """
    action = json.loads(HUBSPOT_DYNAMIC_FIXTURE_PATH.read_text(encoding="utf-8"))
    adapted = adapt_action_schema(action)

    assert adapted.schema["properties"]["contact_properties"] == {
        "type": "object",
        "properties": {},
        "description": "Contact Properties — Enter values for each selected property. Email is required.",
    }
    assert "email" not in adapted.schema["properties"]["contact_properties"]["properties"]
    dynamic = [item for item in adapted.diagnostics if item.code == "dynamic_fields_unavailable"]
    assert len(dynamic) == 2  # blocks and the corresponding inputFields metadata entry
    assert all(item.category == "capability" and item.severity == "warning" for item in dynamic)
    assert [item.source_path for item in dynamic] == [
        ("blocks", "contact_properties", "fieldsGenerator"),
        ("inputFields", 1, "fieldsGenerator"),
    ]

    payload = {"selected_properties": ["email"], "contact_properties": {}}
    result = validate_payload(payload, adapted.schema, schema_diagnostics=adapted.diagnostics)
    assert result.status == "incomplete"
    assert result.is_complete is False
    assert not [item for item in result.diagnostics if item.category == "payload"]

    generated = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics)
    assert generated.cases
    assert all(case.expected_status != "valid" for case in generated.cases)
    assert any(case.expected_status == "incomplete" for case in generated.cases)


def test_official_empty_no_input_schema_adapts_to_empty_object():
    action = json.loads(EMPTY_INPUT_FIXTURE_PATH.read_text(encoding="utf-8"))

    adapted = adapt_action_schema(action)

    assert adapted.schema == {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {},
    }
    assert adapted.diagnostics == ()
    assert validate_payload({}, adapted.schema).status == "valid"


def test_nonempty_schema_without_root_is_still_rejected():
    with pytest.raises(SchemaAdapterError) as caught:
        adapt_action_schema({"steps": {}, "blocks": {"field": {"type": "string"}}, "inputFields": []})

    assert caught.value.diagnostics[0].code == "missing_root"
    assert caught.value.diagnostics[0].source_path == ("steps",)


def _simple_condition_schema(condition, *, controller_type="string", controller_required=False):
    controller = {"type": controller_type}
    if controller_required:
        controller["required"] = True
    return {
        "steps": {"root": ["mode", "target"]},
        "blocks": {
            "mode": controller,
            "target": {"type": "string", "required": True, "visibilityCondition": condition},
        },
    }


def _codes(result):
    return [item.code for item in result.diagnostics]


def test_simple_controller_presence_null_and_value_semantics():
    schema = adapt_action_schema(_simple_condition_schema("context?.inputData?.mode === 'on'")).schema

    assert validate_payload({}, schema).status == "valid"
    null_controller = validate_payload({"mode": None}, schema)
    assert null_controller.status == "invalid"
    assert _codes(null_controller) == ["type"]
    assert validate_payload({"mode": "off"}, schema).status == "valid"
    assert _codes(validate_payload({"mode": "on"}, schema)) == ["required"]
    assert validate_payload({"mode": "on", "target": "value"}, schema).status == "valid"


def test_nested_controller_paths_require_each_level_only_inside_the_condition():
    adapted = adapt_action_schema({
        "steps": {"root": ["settings", "target"], "settings": ["settings.mode"]},
        "blocks": {
            "settings": {"type": "input groups"},
            "settings.mode": {"type": "string"},
            "target": {
                "type": "string",
                "visibilityCondition": "context?.inputData?.settings?.mode === 'on'",
            },
        },
    })
    condition = adapted.schema["allOf"][0]["if"]
    assert condition == {
        "type": "object",
        "required": ["settings"],
        "properties": {
            "settings": {
                "type": "object",
                "required": ["mode"],
                "properties": {"mode": {"const": "on"}},
            }
        },
    }
    assert validate_payload({}, adapted.schema).status == "valid"
    assert validate_payload({"settings": {}}, adapted.schema).status == "valid"
    assert _codes(validate_payload({"settings": {"mode": None}}, adapted.schema)) == ["type"]
    assert _codes(validate_payload({"settings": {"mode": "off"}}, adapted.schema)) == []
    assert _codes(validate_payload({"settings": {"mode": "on"}}, adapted.schema)) == ["required"]


def test_controller_group_null_does_not_activate_the_target_requirement():
    schema = adapt_action_schema({
        "steps": {"root": ["settings", "target"], "settings": ["settings.mode"]},
        "blocks": {
            "settings": {"type": "input groups"},
            "settings.mode": {"type": "string"},
            "target": {"type": "string", "visibilityCondition": "context?.inputData?.settings?.mode === 'on'"},
        },
    }).schema

    assert _codes(validate_payload({"settings": None}, schema)) == ["type"]


def test_target_inside_nested_groups_requires_each_target_container():
    schema = adapt_action_schema({
        "steps": {"root": ["mode", "destination"], "destination": ["destination.inner"], "destination.inner": ["destination.inner.message"]},
        "blocks": {
            "mode": {"type": "string"},
            "destination": {"type": "input groups"},
            "destination.inner": {"type": "input groups"},
            "destination.inner.message": {
                "type": "string",
                "visibilityCondition": "context?.inputData?.mode === 'on'",
            },
        },
    }).schema
    then = schema["allOf"][0]["then"]
    assert then == {
        "type": "object",
        "required": ["destination"],
        "properties": {
            "destination": {
                "type": "object",
                "required": ["inner"],
                "properties": {
                    "inner": {"type": "object", "required": ["message"]}
                },
            }
        },
    }
    assert _codes(validate_payload({"mode": "on"}, schema)) == ["required"]
    assert _codes(validate_payload({"mode": "on", "destination": {}}, schema)) == ["required"]
    assert _codes(validate_payload({"mode": "on", "destination": {"inner": {}}}, schema)) == ["required"]
    assert validate_payload({"mode": "off"}, schema).status == "valid"


def test_controller_retains_its_independent_base_required_constraint():
    adapted = adapt_action_schema(_simple_condition_schema(
        "context?.inputData?.mode === 'on'", controller_required=True
    ))

    assert adapted.schema["required"] == ["mode"]
    assert "target" not in adapted.schema.get("required", [])
    assert _codes(validate_payload({"target": "value"}, adapted.schema)) == ["required"]


def test_multiple_conditions_are_sorted_deterministically_in_all_of():
    condition = "context?.inputData?.mode === 'on'"
    first = {
        "steps": {"root": ["mode", "z_target", "a_target"]},
        "blocks": {
            "mode": {"type": "string"},
            "z_target": {"type": "string", "visibilityCondition": condition},
            "a_target": {"type": "string", "visibilityCondition": condition},
        },
    }
    reversed_schema = {
        "steps": {"root": ["a_target", "z_target", "mode"]},
        "blocks": {
            "a_target": {"type": "string", "visibilityCondition": condition},
            "z_target": {"type": "string", "visibilityCondition": condition},
            "mode": {"type": "string"},
        },
    }
    first_all_of = adapt_action_schema(first).schema["allOf"]
    reversed_all_of = adapt_action_schema(reversed_schema).schema["allOf"]

    assert first_all_of == reversed_all_of
    assert len(first_all_of) == 2
    assert [rule["then"]["required"] for rule in first_all_of] == [["a_target"], ["z_target"]]


def test_exact_duplicate_rules_are_deduplicated():
    rule = _VisibilityRule(("mode",), "on", (), "target", ("blocks", "target", "visibilityCondition"))
    assert _deduplicate_visibility_rules([rule, rule]) == (rule,)


def test_distinct_conditions_for_the_same_target_remain_independent_implications():
    source_path = ("blocks", "target", "visibilityCondition")
    rules = [
        _VisibilityRule(("mode",), value, (), "target", source_path)
        for value in ("off", "on")
    ]
    implications = [_visibility_implication(rule) for rule in _deduplicate_visibility_rules(rules)]
    schema = {
        "type": "object",
        "properties": {"mode": {"type": "string"}, "target": {"type": "string"}},
        "allOf": implications,
    }

    assert [item["if"]["properties"]["mode"]["const"] for item in implications] == ["off", "on"]
    assert _codes(validate_payload({"mode": "on"}, schema)) == ["required"]
    assert _codes(validate_payload({"mode": "off"}, schema)) == ["required"]
    assert _codes(validate_payload({"mode": "other"}, schema)) == []


@pytest.mark.parametrize("condition", [
    "context?.inputData?.mode !== 'payload-sentinel'",
    'context?.inputData?.mode === "payload\\\"sentinel"',
    'context?.inputData?.mode === "payload-sentinel" ',
    "context.inputData.mode === 'payload-sentinel'",
    'context?.inputData?.mode === true',
    'context?.inputData?.mode === "payload-sentinel" && context?.inputData?.other === "off"',
    "context?.inputData?.mode === 'payload-sentinel' || context?.inputData?.mode === 'off'",
    'context?.inputData?.mode === "payload-sentinel" ?? "off"',
    'context?.inputData?.mode === "payload-sentinel" ? true : false',
    '!!context?.inputData?.mode',
    'context?.inputData?.mode === "payload-sentinel" && !!context?.inputData?.other',
    'context?.inputData?.mode?.["value"] === "payload-sentinel"',
    'context?.inputData?.mode?.value ?? context?.inputData?.mode === "payload-sentinel"',
    "context?.inputData?.mode === 'payload\\'sentinel'",
    "prefix context?.inputData?.mode === 'payload-sentinel'",
    "context?.inputData?.mode === 'payload-sentinel' trailing",
])
def test_unsupported_condition_syntax_adds_capability_without_rule(condition):
    adapted = adapt_action_schema(_simple_condition_schema(condition))

    assert "allOf" not in adapted.schema
    assert len(adapted.diagnostics) == 1
    diagnostic = adapted.diagnostics[0]
    assert diagnostic.code == "visibility_condition_unsupported"
    assert diagnostic.source_path == ("blocks", "target", "visibilityCondition")
    assert "payload-sentinel" not in diagnostic.message
    assert "payload-sentinel" not in (diagnostic.expected or "")
    assert "target" not in adapted.schema.get("required", [])


@pytest.mark.parametrize("condition", [None, 17, [], {}])
def test_non_string_condition_is_capability_diagnostic_not_adapter_error(condition):
    adapted = adapt_action_schema(_simple_condition_schema(condition))

    assert "allOf" not in adapted.schema
    assert len(adapted.diagnostics) == 1
    assert adapted.diagnostics[0].code == "visibility_condition_unsupported"
    assert adapted.diagnostics[0].source_path == ("blocks", "target", "visibilityCondition")


@pytest.mark.parametrize("condition", [
    "context?.inputData?.missing?.mode === 'on'",
    "context?.inputData?.mode?.child === 'on'",
])
def test_unresolved_or_non_object_controller_path_is_capability_diagnostic(condition):
    adapted = adapt_action_schema(_simple_condition_schema(condition))

    assert "allOf" not in adapted.schema
    assert len(adapted.diagnostics) == 1
    assert adapted.diagnostics[0].code == "visibility_condition_unsupported"
    assert adapted.diagnostics[0].source_path == ("blocks", "target", "visibilityCondition")


def test_synthetic_dynamic_dropdown_and_multiselect_keep_types_without_enums():
    schema = {
        "steps": {"root": ["dropdown", "many"]},
        "blocks": {
            "dropdown": {"type": "dropdown", "enableSearchApi": True},
            "many": {"type": "multiselect", "willDynamicFetchOptions": True},
        },
    }

    adapted = adapt_action_schema(schema)

    assert adapted.schema["properties"]["dropdown"]["type"] == "string"
    assert "enum" not in adapted.schema["properties"]["dropdown"]
    assert adapted.schema["properties"]["many"]["type"] == "array"
    assert adapted.schema["properties"]["many"]["items"] == {"type": "string"}
    assert [item.code for item in adapted.diagnostics] == [
        "dynamic_options_unavailable", "dynamic_options_unavailable"
    ]
    assert all(item.category == "capability" for item in adapted.diagnostics)


def test_synthetic_dictionary_maps_string_values():
    adapted = adapt_action_schema({
        "steps": {"root": ["metadata"]},
        "blocks": {"metadata": {"type": "dictionary", "label": "Metadata"}},
    })

    assert adapted.schema["properties"]["metadata"] == {
        "type": "object",
        "additionalProperties": {"type": "string"},
        "description": "Metadata",
    }


def test_unknown_field_type_is_unconstrained_but_preserves_required():
    adapted = adapt_action_schema({
        "steps": {"root": ["mystery"]},
        "blocks": {"mystery": {"type": "future-widget", "required": True}},
    })

    assert adapted.schema["properties"]["mystery"] == {}
    assert adapted.schema["required"] == ["mystery"]
    diagnostic = adapted.diagnostics[0]
    assert diagnostic.code == "unsupported_field_type"
    assert diagnostic.source_path == ("blocks", "mystery", "type")
    assert "future-widget" not in diagnostic.message


def test_dotted_identifiers_become_nested_group_leaf_names():
    adapted = adapt_action_schema({
        "steps": {"root": ["group"], "group": ["group.leaf"]},
        "blocks": {
            "group": {"type": "input groups"},
            "group.leaf": {"type": "string", "required": True},
        },
    })

    assert adapted.schema["properties"]["group"]["properties"] == {"leaf": {"type": "string"}}
    assert adapted.schema["properties"]["group"]["required"] == ["leaf"]


def test_duplicate_generated_property_names_are_structural_errors_without_partial_schema():
    with pytest.raises(SchemaAdapterError) as caught:
        adapt_action_schema({
            "steps": {"root": ["one.same", "two.same"]},
            "blocks": {
                "one.same": {"type": "string"},
                "two.same": {"type": "string"},
            },
        })

    assert caught.value.diagnostics[0].code == "duplicate_property"
    assert caught.value.diagnostics[0].source_path == ("steps", "root", 1)
    assert not hasattr(caught.value, "schema")


@pytest.mark.parametrize("schema,code,path", [
    ({"steps": {"root": ["missing"]}, "blocks": {}}, "missing_block", ("steps", "root", 0)),
    ({"steps": {"root": ["group"]}, "blocks": {"group": {"type": "input groups"}}}, "missing_group_steps", ("steps", "group")),
    ({"steps": {"root": "field"}, "blocks": {}}, "invalid_step", ("steps",)),
    ({"steps": {"root": []}, "blocks": []}, "invalid_blocks", ("blocks",)),
    ({"steps": [] , "blocks": {}}, "invalid_steps", ("steps",)),
])
def test_malformed_source_structures_raise_controlled_errors(schema, code, path):
    with pytest.raises(SchemaAdapterError) as caught:
        adapt_action_schema(schema)

    assert caught.value.diagnostics[0].code == code
    assert caught.value.diagnostics[0].source_path == path
    assert str(caught.value) == "Unable to adapt the source schema"
    assert not hasattr(caught.value, "schema")


def test_non_object_top_level_source_is_rejected():
    with pytest.raises(SchemaAdapterError) as caught:
        adapt_action_schema([])
    assert caught.value.diagnostics[0].code == "invalid_input_schema"
    assert caught.value.diagnostics[0].source_path == ()


def test_recursive_input_group_is_rejected():
    with pytest.raises(SchemaAdapterError) as caught:
        adapt_action_schema({
            "steps": {"root": ["group"], "group": ["group"]},
            "blocks": {"group": {"type": "input groups"}},
        })
    assert caught.value.diagnostics[0].code == "cyclic_group"
