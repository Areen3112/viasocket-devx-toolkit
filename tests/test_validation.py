import json

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError as JsonSchemaDefinitionError

from viasocket_devx.diagnostics import Diagnostic, SchemaDefinitionError
from viasocket_devx.validation import validate_payload

DRAFT = "https://json-schema.org/draft/2020-12/schema"


def test_valid_simple_object():
    result = validate_payload(
        {"name": "Ada", "active": True},
        {"$schema": DRAFT, "type": "object", "properties": {
            "name": {"type": "string"}, "active": {"type": "boolean"}
        }, "required": ["name", "active"]},
    )
    assert result.status == "valid"
    assert result.is_valid is True
    assert result.is_complete is True
    assert result.diagnostics == ()


def test_missing_required_property():
    result = validate_payload({}, {"type": "object", "required": ["name"]})
    assert [(item.code, item.instance_path) for item in result.diagnostics] == [("required", ())]
    assert result.status == "invalid"


def test_incorrect_primitive_type():
    result = validate_payload("not a number", {"type": "number"})
    assert result.diagnostics[0].code == "type"
    assert result.diagnostics[0].actual == "string"


def test_boolean_is_not_reported_as_integer():
    result = validate_payload(True, {"type": "integer"})
    assert result.status == "invalid"
    assert result.diagnostics[0].actual == "boolean"


@pytest.mark.parametrize("value,expected_type", [
    (None, "null"),
    (False, "boolean"),
    (4, "integer"),
    (4.0, "integer"),
    (4.5, "number"),
    ("text", "string"),
    ([1], "array"),
    ({"key": "value"}, "object"),
    ((1,), "unknown"),
])
def test_safe_actual_descriptor_covers_json_types_and_unknown(value, expected_type):
    result = validate_payload(value, {"not": {}})
    assert result.diagnostics[0].actual == expected_type


def test_enum_violation():
    result = validate_payload("private-payload-sentinel", {"enum": ["red", "blue"]})
    assert result.diagnostics[0].code == "enum"
    assert result.diagnostics[0].expected == "one of the values declared by the schema"


@pytest.mark.parametrize("value,keyword", [(2, "minimum"), (12, "maximum")])
def test_minimum_and_maximum_violations(value, keyword):
    schema = {"minimum": 5, "maximum": 10}
    result = validate_payload(value, schema)
    assert keyword in [item.code for item in result.diagnostics]


def test_nested_object_error_path():
    result = validate_payload(
        {"profile": {"age": "old"}},
        {"type": "object", "properties": {"profile": {
            "type": "object", "properties": {"age": {"type": "integer"}}
        }}},
    )
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "type"
    assert diagnostic.instance_path == ("profile", "age")
    assert diagnostic.schema_path[-1] == "type"


def test_array_item_type_error_has_indexed_path():
    result = validate_payload([1, "wrong"], {"type": "array", "items": {"type": "integer"}})
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "type"
    assert diagnostic.instance_path == (1,)
    assert diagnostic.actual == "string"


def test_additional_properties_rejection():
    result = validate_payload(
        {"known": "ok", "secret-key": "private-payload-sentinel"},
        {"type": "object", "properties": {"known": {"type": "string"}}, "additionalProperties": False},
    )
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "additionalProperties"
    assert diagnostic.message == "Object contains a property not allowed by the schema."
    assert "private-payload-sentinel" not in diagnostic.message
    assert "secret-key" not in diagnostic.message


def test_multiple_errors_are_collected_without_values():
    result = validate_payload(
        {"age": "bad", "name": 3},
        {"type": "object", "properties": {
            "age": {"type": "integer"}, "name": {"type": "string"}
        }},
    )
    assert [item.code for item in result.diagnostics] == ["type", "type"]
    assert len(result.diagnostics) == 2


def test_malformed_schema_raises_safe_schema_definition_error():
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload("private-payload-sentinel", {"type": "made-up-type"})
    assert caught.value.diagnostics[0].code == "invalid_schema"
    assert str(caught.value) == "Invalid JSON Schema definition"
    assert "private-payload-sentinel" not in str(caught.value)
    assert "made-up-type" not in str(caught.value)


@pytest.mark.parametrize("schema,payload", [
    ({"pattern": "["}, "private-payload-sentinel"),
    ({"type": "object", "patternProperties": {"[": {"type": "string"}}}, {"key": "value"}),
])
def test_check_schema_rejects_malformed_pattern_syntax(schema, payload):
    with pytest.raises(JsonSchemaDefinitionError):
        Draft202012Validator.check_schema(schema)

    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload(payload, schema)
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "invalid_schema"
    assert diagnostic.message == "Schema is not a valid JSON Schema Draft 2020-12 document."
    assert "[" not in diagnostic.message
    assert "private-payload-sentinel" not in str(caught.value)


@pytest.mark.parametrize("schema,payload", [
    ({"pattern": "["}, "private-payload-sentinel"),
    ({"type": "object", "patternProperties": {"[": {"type": "string"}}}, {"key": "private-payload-sentinel"}),
])
def test_validation_regex_error_is_converted_to_safe_schema_error(monkeypatch, schema, payload):
    monkeypatch.setattr(Draft202012Validator, "check_schema", staticmethod(lambda schema: None))

    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload(payload, schema)

    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "invalid_schema_pattern"
    assert diagnostic.message == "Schema contains a malformed regular expression."
    assert "[" not in diagnostic.message
    assert "private-payload-sentinel" not in diagnostic.message
    assert "private-payload-sentinel" not in str(caught.value)


def test_local_ref_resolves_within_supplied_schema():
    schema = {
        "$schema": DRAFT,
        "$ref": "#/$defs/person",
        "$defs": {"person": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    }
    result = validate_payload({"name": "Ada"}, schema)
    assert result.status == "valid"


def test_unresolved_local_ref_raises_controlled_schema_error():
    schema = {"$schema": DRAFT, "$ref": "#/$defs/missing"}
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload({"value": "private-payload-sentinel"}, schema)
    assert caught.value.diagnostics[0].code == "unresolved_reference"
    assert str(caught.value) == "Invalid JSON Schema definition"
    assert "private-payload-sentinel" not in str(caught.value)
    assert "missing" not in str(caught.value)


def test_external_ref_is_never_fetched_and_fails_controlled(monkeypatch):
    import urllib.request

    def fail_if_fetched(*args, **kwargs):
        raise AssertionError("external schema retrieval must not be attempted")

    monkeypatch.setattr(urllib.request, "urlopen", fail_if_fetched)
    schema = {"$schema": DRAFT, "$ref": "https://example.invalid/schema.json"}
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload("private-payload-sentinel", schema)
    assert caught.value.diagnostics[0].code == "unresolved_reference"
    assert str(caught.value) == "Invalid JSON Schema definition"


def test_diagnostics_are_deterministic_across_repeated_runs():
    payload = {"z": "wrong", "a": "also wrong"}
    schema = {"type": "object", "properties": {"a": {"type": "integer"}, "z": {"type": "boolean"}}}
    first = validate_payload(payload, schema).to_dict()
    second = validate_payload(payload, schema).to_dict()
    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_normalized_messages_and_descriptors_never_include_payload_values():
    sentinel = "private-payload-sentinel"
    result = validate_payload(sentinel, {"type": "integer"})
    diagnostic = result.diagnostics[0]

    assert sentinel not in diagnostic.message
    assert sentinel not in (diagnostic.expected or "")
    assert diagnostic.actual == "string"
    assert sentinel not in json.dumps(result.to_dict())


def test_known_core_validation_and_annotation_keywords_do_not_report_capabilities():
    schema = {
        "$schema": DRAFT,
        "$id": "urn:example:schema",
        "$comment": "comment",
        "$anchor": "root",
        "$defs": {"named": {"type": "string"}},
        "title": "A string",
        "description": "A described string",
        "default": {"x-data": "not a schema"},
        "examples": [{"x-data": "also data"}],
        "deprecated": False,
        "readOnly": False,
        "writeOnly": False,
        "format": "email",
        "contentEncoding": "base64",
        "contentMediaType": "application/json",
        "contentSchema": {"type": "object"},
        "contains": {"type": "string"},
        "minContains": 1,
        "maxContains": 2,
        "type": "string",
        "minLength": 1,
    }

    result = validate_payload("x", schema)
    assert result.status == "valid"
    assert result.is_complete is True
    assert result.diagnostics == ()


def test_unknown_keyword_at_root_produces_capability_diagnostic():
    result = validate_payload({}, {"x_vendor_rule": {"private": "schema data"}})
    assert result.status == "incomplete"
    assert result.is_complete is False
    assert [(item.code, item.schema_path) for item in result.diagnostics] == [
        ("unknown_schema_keyword", ("x_vendor_rule",))
    ]
    assert result.diagnostics[0].message == "Schema contains a keyword whose constraints were not evaluated."


@pytest.mark.parametrize("schema,payload,expected_path", [
    ({"properties": {"field": {"x_vendor_rule": True}}}, {}, ("properties", "field", "x_vendor_rule")),
    ({"patternProperties": {"^field": {"x_vendor_rule": True}}}, {}, ("patternProperties", "^field", "x_vendor_rule")),
    ({"additionalProperties": {"x_vendor_rule": True}}, {}, ("additionalProperties", "x_vendor_rule")),
    ({"propertyNames": {"x_vendor_rule": True}}, {}, ("propertyNames", "x_vendor_rule")),
    ({"items": {"x_vendor_rule": True}}, [], ("items", "x_vendor_rule")),
    ({"prefixItems": [{"x_vendor_rule": True}]}, [], ("prefixItems", 0, "x_vendor_rule")),
    ({"contains": {"x_vendor_rule": True}}, [{}], ("contains", "x_vendor_rule")),
    ({"allOf": [{"x_vendor_rule": True}]}, {}, ("allOf", 0, "x_vendor_rule")),
    ({"anyOf": [{"x_vendor_rule": True}]}, {}, ("anyOf", 0, "x_vendor_rule")),
    ({"oneOf": [{"x_vendor_rule": True}]}, {}, ("oneOf", 0, "x_vendor_rule")),
    ({"not": {"x_vendor_rule": True}}, {}, ("not", "x_vendor_rule")),
    ({"if": {"x_vendor_rule": True}}, {}, ("if", "x_vendor_rule")),
    ({"then": {"x_vendor_rule": True}}, {}, ("then", "x_vendor_rule")),
    ({"else": {"x_vendor_rule": True}}, {}, ("else", "x_vendor_rule")),
    ({"dependentSchemas": {"flag": {"x_vendor_rule": True}}}, {}, ("dependentSchemas", "flag", "x_vendor_rule")),
    ({"$defs": {"named": {"x_vendor_rule": True}}}, {}, ("$defs", "named", "x_vendor_rule")),
    ({"definitions": {"named": {"x_vendor_rule": True}}}, {}, ("definitions", "named", "x_vendor_rule")),
    ({"unevaluatedProperties": {"x_vendor_rule": True}}, {}, ("unevaluatedProperties", "x_vendor_rule")),
    ({"unevaluatedItems": {"x_vendor_rule": True}}, [], ("unevaluatedItems", "x_vendor_rule")),
    ({"contentSchema": {"x_vendor_rule": True}}, "encoded", ("contentSchema", "x_vendor_rule")),
])
def test_scans_only_schema_bearing_locations(schema, payload, expected_path):
    result = validate_payload(payload, schema)
    matches = [item for item in result.diagnostics if item.code == "unknown_schema_keyword"]
    assert len(matches) == 1
    assert matches[0].schema_path == expected_path
    assert result.is_complete is False


def test_recurses_through_nested_combinations_of_schema_locations():
    schema = {
        "properties": {
            "records": {
                "allOf": [{
                    "items": {
                        "properties": {
                            "name": {"x_vendor_rule": {"private": "must not be echoed"}}
                        }
                    }
                }]
            }
        }
    }
    result = validate_payload({"records": [{"name": "ok"}]}, schema)
    assert result.status == "incomplete"
    assert result.diagnostics[0].schema_path == (
        "properties", "records", "allOf", 0, "items", "properties", "name", "x_vendor_rule"
    )
    assert "must not be echoed" not in result.diagnostics[0].message


def test_data_bearing_keywords_are_not_traversed_as_schemas():
    data = {"x_vendor_rule": {"nested": {"type": "invented"}}}
    schema = {
        "const": data,
        "enum": [data],
        "default": data,
        "examples": [data],
    }
    result = validate_payload(data, schema)
    assert result.status == "valid"
    assert result.diagnostics == ()


@pytest.mark.parametrize("value", [True, False], ids=["true-schema", "false-schema"])
@pytest.mark.parametrize(
    "location,schema,payload,valid_when_true,valid_when_false",
    [
        ("properties", lambda value: {"properties": {"x": value}}, {"x": 1}, True, False),
        ("patternProperties", lambda value: {"patternProperties": {"^x$": value}}, {"x": 1}, True, False),
        ("additionalProperties", lambda value: {"additionalProperties": value}, {"x": 1}, True, False),
        ("propertyNames", lambda value: {"propertyNames": value}, {"x": 1}, True, False),
        ("items", lambda value: {"items": value}, [1], True, False),
        ("prefixItems", lambda value: {"prefixItems": [value]}, [1], True, False),
        ("contains", lambda value: {"contains": value}, [1], True, False),
        ("allOf", lambda value: {"allOf": [value]}, {}, True, False),
        ("anyOf", lambda value: {"anyOf": [value]}, {}, True, False),
        ("oneOf", lambda value: {"oneOf": [value]}, {}, True, False),
        ("not", lambda value: {"not": value}, {}, False, True),
        (
            "if",
            lambda value: {"if": value, "then": {"type": "object"}, "else": {"type": "array"}},
            {},
            True,
            False,
        ),
        ("then", lambda value: {"if": True, "then": value}, {}, True, False),
        ("else", lambda value: {"if": False, "else": value}, {}, True, False),
        ("dependentSchemas", lambda value: {"dependentSchemas": {"trigger": value}}, {"trigger": 1}, True, False),
        ("$defs", lambda value: {"$defs": {"named": value}}, {}, True, True),
        ("definitions", lambda value: {"definitions": {"named": value}}, {}, True, True),
        ("unevaluatedProperties", lambda value: {"unevaluatedProperties": value}, {"x": 1}, True, False),
        ("unevaluatedItems", lambda value: {"unevaluatedItems": value}, [1], True, False),
        ("contentSchema", lambda value: {"contentSchema": value}, "encoded", True, True),
    ],
    ids=lambda case: case if isinstance(case, str) else None,
)
def test_boolean_subschemas_are_scanned_and_validated_by_location(
    value, location, schema, payload, valid_when_true, valid_when_false
):
    result = validate_payload(payload, schema(value))

    assert result.is_complete is True
    assert not [item for item in result.diagnostics if item.category == "capability"]
    expected_valid = valid_when_true if value else valid_when_false
    assert result.status == ("valid" if expected_valid else "invalid"), location


def test_unknown_keyword_diagnostics_are_deterministic_and_not_duplicated():
    first_schema = {
        "z_root_extension": True,
        "a_root_extension": True,
        "properties": {
            "record": {"z_nested_extension": True, "a_nested_extension": True},
        },
    }
    reversed_schema = {
        "properties": {
            "record": {"a_nested_extension": True, "z_nested_extension": True},
        },
        "a_root_extension": True,
        "z_root_extension": True,
    }

    first = validate_payload({"record": {}}, first_schema)
    reversed_result = validate_payload({"record": {}}, reversed_schema)
    first_capabilities = [item for item in first.diagnostics if item.code == "unknown_schema_keyword"]
    reversed_capabilities = [item for item in reversed_result.diagnostics if item.code == "unknown_schema_keyword"]

    assert first.to_dict() == reversed_result.to_dict()
    assert len(first_capabilities) == 4
    assert len(reversed_capabilities) == 4
    assert len({item.schema_path for item in first_capabilities}) == 4


def test_capability_diagnostic_serialization_excludes_payload_sentinel():
    sentinel = "payload-value-sentinel"
    result = validate_payload(
        {"credential": sentinel},
        {"x_vendor_rule": {"enabled": True}},
    )
    capability_diagnostics = [
        item.to_dict() for item in result.diagnostics if item.category == "capability"
    ]

    assert len(capability_diagnostics) == 1
    assert sentinel not in json.dumps(capability_diagnostics)


def test_non_draft_2020_schema_declaration_is_rejected_consistently():
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload("value", {"$schema": "https://json-schema.org/draft/2019-09/schema", "type": "string"})
    assert caught.value.diagnostics[0].code == "unsupported_dialect"
    assert caught.value.diagnostics[0].message == "Only JSON Schema Draft 2020-12 is supported."
    assert str(caught.value) == "Invalid JSON Schema definition"


def test_unsupported_required_vocabulary_is_a_controlled_schema_error():
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload("value", {"$vocabulary": {"https://example.invalid/vocab/custom": True}})
    assert caught.value.diagnostics[0].code == "unsupported_vocabulary"
    assert caught.value.diagnostics[0].message == "Schema requires a vocabulary that this validator does not support."
    assert str(caught.value) == "Invalid JSON Schema definition"


def test_format_assertion_vocabulary_is_unsupported_when_required():
    vocabulary = "https://json-schema.org/draft/2020-12/vocab/format-assertion"
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload("not-an-email", {"$vocabulary": {vocabulary: True}})
    assert caught.value.diagnostics[0].code == "unsupported_vocabulary"


def test_supported_required_vocabulary_and_optional_unknown_vocabulary_are_not_fatal():
    schema = {
        "$vocabulary": {
            "https://json-schema.org/draft/2020-12/vocab/core": True,
            "https://example.invalid/vocab/optional": False,
        },
        "type": "string",
    }
    result = validate_payload("value", schema)
    assert result.status == "valid"


def test_unknown_keyword_combined_with_payload_error_is_invalid_and_incomplete():
    result = validate_payload(
        {"count": "not an integer"},
        {"properties": {"count": {"type": "integer", "x_vendor_rule": True}}},
    )
    assert result.status == "invalid"
    assert result.is_valid is False
    assert result.is_complete is False
    assert {item.category for item in result.diagnostics} == {"payload", "capability"}


def _adapter_capability(code="dynamic_options_unavailable", source_path=("blocks", "field", "options")):
    return Diagnostic(
        category="capability",
        code=code,
        severity="warning",
        message="Field option membership cannot be validated offline.",
        source_path=source_path,
        expected="a statically known set of field options",
    )


def test_valid_payload_with_supplied_adapter_diagnostic_is_incomplete_and_preserves_fields():
    supplied = _adapter_capability()

    result = validate_payload({}, {"type": "object"}, schema_diagnostics=(supplied,))

    assert result.status == "incomplete"
    assert result.is_valid is False
    assert result.is_complete is False
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0] is supplied
    assert result.diagnostics[0].to_dict() == supplied.to_dict()
    assert result.diagnostics[0].source_path == ("blocks", "field", "options")


def test_payload_violation_with_supplied_adapter_diagnostic_is_invalid_and_incomplete():
    supplied = _adapter_capability()

    result = validate_payload(
        {"count": "wrong"},
        {"type": "object", "properties": {"count": {"type": "integer"}}},
        schema_diagnostics=(supplied,),
    )

    assert result.status == "invalid"
    assert result.is_valid is False
    assert result.is_complete is False
    assert {item.category for item in result.diagnostics} == {"payload", "capability"}
    assert supplied in result.diagnostics


def test_supplied_diagnostic_order_does_not_change_serialized_result():
    first = _adapter_capability("dynamic_options_unavailable", ("blocks", "a", "options"))
    second = _adapter_capability("visibility_condition_unsupported", ("blocks", "z", "visibilityCondition"))
    schema = {"x_unknown_constraint": True}

    forward = validate_payload({}, schema, schema_diagnostics=(first, second))
    reverse = validate_payload({}, schema, schema_diagnostics=(second, first))

    assert forward.to_dict() == reverse.to_dict()
    assert [
        (item.code, item.source_path)
        for item in forward.diagnostics
        if item.category == "capability"
    ] == [
        ("dynamic_options_unavailable", ("blocks", "a", "options")),
        ("unknown_schema_keyword", None),
        ("visibility_condition_unsupported", ("blocks", "z", "visibilityCondition")),
    ]


def test_duplicate_supplied_diagnostics_are_preserved():
    supplied = _adapter_capability()

    result = validate_payload({}, {"type": "object"}, schema_diagnostics=(supplied, supplied))

    assert result.diagnostics == (supplied, supplied)
    assert result.diagnostics[0] is supplied
    assert result.diagnostics[1] is supplied


def test_schema_diagnostics_generator_is_consumed_once_and_included():
    supplied = _adapter_capability()
    consumed = []

    def diagnostics():
        consumed.append(supplied)
        yield supplied

    result = validate_payload({}, {"type": "object"}, schema_diagnostics=diagnostics())

    assert consumed == [supplied]
    assert result.diagnostics == (supplied,)


def test_non_diagnostic_schema_diagnostic_entry_is_rejected():
    with pytest.raises(TypeError, match="only Diagnostic instances"):
        validate_payload({}, {"type": "object"}, schema_diagnostics=(object(),))


def test_non_iterable_schema_diagnostics_are_rejected():
    with pytest.raises(TypeError, match="iterable of Diagnostic instances"):
        validate_payload({}, {"type": "object"}, schema_diagnostics=object())


@pytest.mark.parametrize("category", ["payload", "schema", "adapter"])
def test_non_capability_schema_diagnostics_are_rejected(category):
    supplied = Diagnostic(category, "wrong_category", "error", "Not a capability diagnostic")

    with pytest.raises(ValueError, match="only capability diagnostics"):
        validate_payload({}, {"type": "object"}, schema_diagnostics=(supplied,))


def test_malformed_schema_still_raises_schema_definition_error_with_supplied_diagnostics():
    with pytest.raises(SchemaDefinitionError) as caught:
        validate_payload(
            "value",
            {"type": "not-a-json-schema-type"},
            schema_diagnostics=(_adapter_capability(),),
        )

    assert caught.value.diagnostics[0].category == "schema"
    assert caught.value.diagnostics[0].code == "invalid_schema"
    assert str(caught.value) == "Invalid JSON Schema definition"
