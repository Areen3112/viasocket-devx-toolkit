import json

import pytest

from viasocket_devx.diagnostics import (
    Diagnostic,
    SchemaAdapterError,
    SchemaDefinitionError,
    ValidationResult,
)


def diagnostic(category, code, severity="error"):
    return Diagnostic(category, code, severity, f"{code} diagnostic")


def test_empty_result_is_valid_and_complete():
    result = ValidationResult()
    assert result.status == "valid"
    assert result.is_valid is True
    assert result.is_complete is True


def test_payload_error_makes_result_invalid():
    result = ValidationResult([diagnostic("payload", "required")])
    assert result.status == "invalid"
    assert result.is_valid is False
    assert result.is_complete is True


def test_capability_diagnostic_makes_otherwise_valid_result_incomplete():
    result = ValidationResult([diagnostic("capability", "unsupported_condition", "warning")])
    assert result.status == "incomplete"
    assert result.is_valid is False
    assert result.is_complete is False


def test_payload_error_and_capability_diagnostic_remain_invalid_and_incomplete():
    payload_error = diagnostic("payload", "type")
    capability = diagnostic("capability", "unsupported_condition", "warning")
    result = ValidationResult([payload_error, capability])
    assert result.status == "invalid"
    assert result.is_valid is False
    assert result.is_complete is False
    assert result.diagnostics == (capability, payload_error)


def test_result_diagnostics_are_immutable_and_serialization_is_json_compatible():
    items = [diagnostic("payload", "required")]
    result = ValidationResult(items)
    items.append(diagnostic("payload", "type"))

    assert len(result.diagnostics) == 1
    with pytest.raises((AttributeError, TypeError)):
        result.diagnostics += (diagnostic("payload", "type"),)
    assert json.loads(json.dumps(result.to_dict(), sort_keys=True))["status"] == "invalid"


def test_result_rejects_fatal_schema_or_adapter_diagnostics():
    for category in ("schema", "adapter"):
        with pytest.raises(ValueError):
            ValidationResult([diagnostic(category, "fatal")])


def test_schema_definition_error_preserves_immutable_diagnostics_without_formatting_them():
    item = diagnostic("schema", "invalid_schema")
    source = [item]
    error = SchemaDefinitionError(source)
    source.clear()

    assert error.diagnostics == (item,)
    assert str(error) == "Invalid JSON Schema definition"
    assert "invalid_schema" not in str(error)
    with pytest.raises((AttributeError, TypeError)):
        error.diagnostics = ()


def test_schema_adapter_error_preserves_diagnostics_and_has_no_partial_schema():
    item = diagnostic("adapter", "missing_block")
    error = SchemaAdapterError([item])
    assert error.diagnostics == (item,)
    assert not hasattr(error, "schema")
    assert str(error) == "Unable to adapt the source schema"


def test_exceptions_reject_empty_or_wrong_category_diagnostics():
    with pytest.raises(ValueError):
        SchemaDefinitionError([])
    with pytest.raises(ValueError):
        SchemaAdapterError([diagnostic("capability", "unsupported_type")])


def test_diagnostic_ordering_is_independent_of_input_order():
    items = [
        Diagnostic("payload", "type", "error", "Wrong type", instance_path=("a", 2)),
        Diagnostic("capability", "unsupported_condition", "warning", "Condition unsupported"),
        Diagnostic("payload", "required", "error", "Missing field", instance_path=("a",)),
    ]

    first = ValidationResult(items)
    second = ValidationResult(reversed(items))
    assert first.diagnostics == second.diagnostics
    assert first.to_dict() == second.to_dict()


def test_mixed_string_and_integer_path_components_sort_safely():
    string_path = Diagnostic(
        "payload", "same", "error", "String path", instance_path=("items", "1")
    )
    integer_path = Diagnostic(
        "payload", "same", "error", "Integer path", instance_path=("items", 1)
    )

    result = ValidationResult([integer_path, string_path])
    assert result.diagnostics == (string_path, integer_path)


@pytest.mark.parametrize("error_type,category", [
    (SchemaDefinitionError, "schema"),
    (SchemaAdapterError, "adapter"),
])
def test_exception_diagnostic_collections_are_deterministic(error_type, category):
    first = Diagnostic(category, "z_code", "error", "Second", source_path=("blocks", 2))
    second = Diagnostic(category, "a_code", "error", "First", source_path=("blocks", 1))

    first_error = error_type([first, second])
    second_error = error_type([second, first])
    assert first_error.diagnostics == second_error.diagnostics
    assert [item.code for item in first_error.diagnostics] == ["a_code", "z_code"]
