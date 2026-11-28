"""Offline regression coverage for a small snapshot of viaSocket action schemas."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from viasocket_devx.adapters.viasocket import adapt_action_schema
from viasocket_devx.generators import generate_test_cases
from viasocket_devx.validation import validate_payload


FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "viasocket"
MANIFEST = json.loads((FIXTURE_ROOT / "manifest.json").read_text(encoding="utf-8"))


def _source_dynamic_paths(action_schema):
    paths = []
    for key, block in action_schema.get("blocks", {}).items():
        if isinstance(block, dict) and "fieldsGenerator" in block:
            paths.append(("blocks", key, "fieldsGenerator"))
    for index, block in enumerate(action_schema.get("inputFields", [])):
        if isinstance(block, dict) and "fieldsGenerator" in block:
            paths.append(("inputFields", index, "fieldsGenerator"))
    return paths


def _source_visibility_paths(action_schema):
    return [
        ("blocks", key, "visibilityCondition")
        for key, block in action_schema.get("blocks", {}).items()
        if isinstance(block, dict) and "visibilityCondition" in block
    ]


def _has_static_options(block):
    if block.get("enableSearchApi") or block.get("willDynamicFetchOptions"):
        return False
    options = block.get("options") or []
    return any(
        isinstance(option, dict)
        and option.get("value") is not None
        and option.get("value") != ""
        for option in options
    )


def _source_dynamic_option_paths(action_schema):
    referenced = {
        key
        for refs in action_schema.get("steps", {}).values()
        for key in refs
    }
    return [
        ("blocks", key, "options")
        for key in referenced
        if isinstance(action_schema.get("blocks", {}).get(key), dict)
        and action_schema["blocks"][key].get("type") in ("dropdown", "multiselect")
        and not _has_static_options(action_schema["blocks"][key])
    ]


def _serialized_adaptation(adapted):
    return json.dumps(
        {
            "schema": adapted.schema,
            "diagnostics": [item.to_dict() for item in adapted.diagnostics],
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def test_fixture_manifest_provenance_and_hashes_are_current():
    assert {entry["integration"] for entry in MANIFEST["actions"]} == {
        "Slack", "HubSpot", "Asana", "Google Sheets", "Google Drive", "Shopify"
    }
    assert all(entry["retrieval_date"] == "2026-11-28" for entry in MANIFEST["actions"])

    for entry in MANIFEST["actions"]:
        fixture = FIXTURE_ROOT / entry["fixture"]
        assert fixture.is_file()
        assert hashlib.sha256(fixture.read_bytes()).hexdigest() == entry["sha256"]
        assert entry["input_schema_fields_removed"] == []
        assert entry["expected_adapter_result"] == "success"


@pytest.mark.parametrize("entry", MANIFEST["actions"], ids=lambda entry: entry["fixture"])
def test_catalog_schema_adapts_deterministically_and_diagnostics_survive_validation(entry):
    source = json.loads((FIXTURE_ROOT / entry["fixture"]).read_text(encoding="utf-8"))
    assert set(source) == {"steps", "blocks", "inputFields"}

    adapted = adapt_action_schema(source)
    repeated = adapt_action_schema(source)
    assert adapted.schema == repeated.schema
    assert _serialized_adaptation(adapted) == _serialized_adaptation(repeated)

    # Calling the generic validator checks the adapted schema with Draft 2020-12.
    result = validate_payload({}, adapted.schema, schema_diagnostics=adapted.diagnostics)
    for diagnostic in adapted.diagnostics:
        assert diagnostic in result.diagnostics

    expected_diagnostics = [
        (item["code"], tuple(item["source_path"]) if item["source_path"] is not None else None)
        for item in entry["expected_capability_diagnostics"]
    ]
    actual_diagnostics = [(item.code, item.source_path) for item in adapted.diagnostics]
    assert actual_diagnostics == expected_diagnostics

    generated_paths = [
        item.source_path for item in adapted.diagnostics if item.code == "dynamic_fields_unavailable"
    ]
    assert generated_paths == sorted(_source_dynamic_paths(source))

    unsupported_condition_paths = [
        item.source_path
        for item in adapted.diagnostics
        if item.code == "visibility_condition_unsupported"
    ]
    # All conditions in these selected snapshots are outside the bounded parser grammar.
    assert unsupported_condition_paths == sorted(
        path for code, path in expected_diagnostics if code == "visibility_condition_unsupported"
    )
    # Any remaining source conditions are the adapter's supported conditions.
    assert len(_source_visibility_paths(source)) == (
        len(unsupported_condition_paths) + len(adapted.schema.get("allOf", []))
    )

    dynamic_option_paths = [
        item.source_path
        for item in adapted.diagnostics
        if item.code == "dynamic_options_unavailable"
    ]
    assert dynamic_option_paths == sorted(_source_dynamic_option_paths(source))


def test_google_drive_generated_payloads_cover_known_valid_and_invalid_contracts():
    entry = next(item for item in MANIFEST["actions"] if item["fixture"] == "google_drive_upload_files.json")
    source = json.loads((FIXTURE_ROOT / entry["fixture"]).read_text(encoding="utf-8"))
    adapted = adapt_action_schema(source)
    generated = generate_test_cases(adapted.schema, schema_diagnostics=adapted.diagnostics)

    baseline = next(case for case in generated.cases if case.description == "valid baseline")
    baseline_result = validate_payload(
        baseline.payload, adapted.schema, schema_diagnostics=adapted.diagnostics
    )
    assert baseline_result.status == "incomplete"
    assert not [item for item in baseline_result.diagnostics if item.category == "payload"]

    invalid_case = next(
        case for case in generated.cases
        if case.description == "incorrect primitive type" and case.field_path == ("convert_file",)
    )
    invalid_result = validate_payload(
        invalid_case.payload, adapted.schema, schema_diagnostics=adapted.diagnostics
    )
    assert invalid_result.status == "invalid"
    assert any(
        item.category == "payload" and item.code == "type" and item.instance_path == ("convert_file",)
        for item in invalid_result.diagnostics
    )
