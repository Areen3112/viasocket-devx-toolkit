import json

import pytest

from viasocket_devx.diagnostics import Diagnostic


@pytest.mark.parametrize("category", ["payload", "schema", "adapter", "capability"])
def test_accepts_each_diagnostic_category(category):
    diagnostic = Diagnostic(category, "sample_code", "warning", "Sample diagnostic")
    assert diagnostic.category == category


@pytest.mark.parametrize("severity", ["error", "warning"])
def test_accepts_supported_severities(severity):
    assert Diagnostic("payload", "sample_code", severity, "Sample diagnostic").severity == severity


@pytest.mark.parametrize("category,severity", [("other", "error"), ("payload", "fatal")])
def test_rejects_invalid_category_or_severity(category, severity):
    with pytest.raises(ValueError):
        Diagnostic(category, "sample_code", severity, "Sample diagnostic")


def test_paths_serialize_as_arrays_and_missing_values_as_null():
    diagnostic = Diagnostic(
        "payload", "required", "error", "Missing nested value",
        instance_path=("destination", 0), schema_path=("properties", "destination"),
    )

    serialized = diagnostic.to_dict()
    assert serialized["instance_path"] == ["destination", 0]
    assert serialized["schema_path"] == ["properties", "destination"]
    assert serialized["source_path"] is None
    assert serialized["expected"] is None
    assert serialized["actual"] is None
    assert set(serialized) == {
        "category", "code", "severity", "message", "instance_path",
        "schema_path", "source_path", "expected", "actual",
    }


def test_serialization_is_json_compatible():
    diagnostic = Diagnostic("payload", "type", "error", "Expected text", expected="string", actual="integer")
    encoded = json.dumps(diagnostic.to_dict(), sort_keys=True)
    assert json.loads(encoded)["actual"] == "integer"


def test_diagnostic_is_immutable_and_actual_is_a_type_descriptor():
    diagnostic = Diagnostic("payload", "type", "error", "Wrong type", actual="integer")
    with pytest.raises((AttributeError, TypeError)):
        diagnostic.message = "changed"
    with pytest.raises(ValueError):
        Diagnostic("payload", "type", "error", "Wrong type", actual="sensitive payload")


@pytest.mark.parametrize("path", [("field", 1.5), ("field", True), ["field", 1]])
def test_rejects_invalid_path_components(path):
    with pytest.raises(TypeError):
        Diagnostic("payload", "type", "error", "Wrong type", instance_path=path)


@pytest.mark.parametrize("expected", [1, ["string"], {"type": "string"}])
def test_rejects_invalid_expected_types(expected):
    with pytest.raises(TypeError):
        Diagnostic("payload", "type", "error", "Wrong type", expected=expected)


@pytest.mark.parametrize("actual", ["private-value", "int", 3, True, {"type": "string"}])
def test_rejects_invalid_actual_descriptors_and_types(actual):
    with pytest.raises((TypeError, ValueError)):
        Diagnostic("payload", "type", "error", "Wrong type", actual=actual)


def test_privacy_contract_is_documented_for_diagnostic_producers():
    documentation = Diagnostic.__doc__
    assert "producer-side contract" in documentation
    assert "never an instance value" in documentation
    assert "never a copied payload value" in documentation
    assert "must never interpolate raw payload values" in documentation
    assert "cannot reliably detect or sanitize" in documentation
