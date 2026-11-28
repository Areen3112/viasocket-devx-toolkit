"""Tests for the local validate command without invoking an installed script."""

import json

import pytest

import viasocket_devx.cli as cli
from viasocket_devx.cli import main
from viasocket_devx.validation import validate_payload


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _run_validate(tmp_path, capsys, schema, payload, *, output_format="text"):
    schema_path = _write_json(tmp_path / "schema.json", schema)
    payload_path = _write_json(tmp_path / "payload.json", payload)
    code = main([
        "validate", "--schema", str(schema_path), "--payload", str(payload_path),
        "--format", output_format,
    ])
    return code, capsys.readouterr()


def _run_generate(tmp_path, capsys, schema, *, seed=0, output_format="text", output_name="cases.json"):
    schema_path = _write_json(tmp_path / "schema.json", schema)
    output_path = tmp_path / output_name
    code = main([
        "generate", "--schema", str(schema_path), "--output", str(output_path),
        "--seed", str(seed), "--format", output_format,
    ])
    return code, capsys.readouterr(), output_path


def test_valid_payload_returns_zero_and_success_text(tmp_path, capsys):
    code, captured = _run_validate(tmp_path, capsys, {"type": "object"}, {"name": "Ada"})
    assert code == 0
    assert "VALID" in captured.out
    assert "Payload conforms" in captured.out
    assert captured.err == ""


def test_invalid_payload_returns_one_and_displays_code_and_field_path(tmp_path, capsys):
    schema = {"type": "object", "properties": {"age": {"type": "integer"}}}
    code, captured = _run_validate(tmp_path, capsys, schema, {"age": "private-value-sentinel"})
    assert code == 1
    assert "INVALID" in captured.out
    assert "ERROR type at /age" in captured.out
    assert "private-value-sentinel" not in captured.out


def test_incomplete_validation_returns_two(tmp_path, capsys):
    code, captured = _run_validate(tmp_path, capsys, {"x-toolkit-constraint": True}, {})
    assert code == 2
    assert "INCOMPLETE" in captured.out
    assert "unknown_schema_keyword" in captured.out


def test_invalid_and_incomplete_returns_invalid_exit_code(tmp_path, capsys):
    schema = {"type": "integer", "x-toolkit-constraint": True}
    code, captured = _run_validate(tmp_path, capsys, schema, "wrong")
    assert code == 1
    assert "INVALID" in captured.out
    assert "unknown_schema_keyword" in captured.out
    assert "type at /<root>" in captured.out


@pytest.mark.parametrize("missing", ["schema", "payload"])
def test_missing_input_file_returns_three_on_stderr(tmp_path, capsys, missing):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    payload_path = _write_json(tmp_path / "payload.json", {})
    if missing == "schema":
        schema_path.unlink()
    else:
        payload_path.unlink()
    code = main(["validate", "--schema", str(schema_path), "--payload", str(payload_path)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "Unable to read the" in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("malformed", ["schema", "payload"])
def test_malformed_json_returns_three_without_traceback(tmp_path, capsys, malformed):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    payload_path = _write_json(tmp_path / "payload.json", {})
    if malformed == "schema":
        schema_path.write_text("{not-json", encoding="utf-8")
    else:
        payload_path.write_text("[not-json", encoding="utf-8")
    code = main(["validate", "--schema", str(schema_path), "--payload", str(payload_path)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "valid JSON" in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    ("malformed", "expected_code"),
    [("schema", "schema_json_error"), ("payload", "payload_json_error")],
)
def test_malformed_json_in_json_format_returns_json_error(tmp_path, capsys, malformed, expected_code):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    payload_path = _write_json(tmp_path / "payload.json", {})
    if malformed == "schema":
        schema_path.write_text("{not-json", encoding="utf-8")
    else:
        payload_path.write_text("[not-json", encoding="utf-8")

    code = main([
        "validate", "--schema", str(schema_path), "--payload", str(payload_path), "--format", "json",
    ])
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert code == 3
    assert output["error"]["code"] == expected_code
    assert output["error"]["diagnostics"] == []
    assert captured.err == ""


def test_schema_definition_error_returns_three(tmp_path, capsys):
    code, captured = _run_validate(tmp_path, capsys, {"type": "made-up-type"}, {})
    assert code == 3
    assert captured.out == ""
    assert "schema_definition_error" in captured.err
    assert "valid JSON Schema" in captured.err
    assert "made-up-type" not in captured.err


def test_schema_definition_error_in_json_format_returns_json_error(tmp_path, capsys):
    code, captured = _run_validate(
        tmp_path, capsys, {"type": "made-up-type"}, {}, output_format="json",
    )
    output = json.loads(captured.out)
    assert code == 3
    assert output["error"]["code"] == "schema_definition_error"
    assert output["error"]["diagnostics"][0]["code"] == "invalid_schema"
    assert captured.err == ""


@pytest.mark.parametrize("argv", [
    ["validate"],
    ["validate", "--schema", "schema.json"],
    [],
])
def test_missing_required_arguments_return_64(argv, capsys):
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 64
    captured = capsys.readouterr()
    assert "usage:" in captured.err


def test_usage_failure_after_json_format_is_partially_parsed_returns_64(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["validate", "--format", "json", "--schema", "schema.json"])
    captured = capsys.readouterr()
    assert caught.value.code == 64
    assert captured.out == ""
    assert "usage:" in captured.err
    assert "required: --payload" in captured.err


def test_unsupported_format_returns_64(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["validate", "--schema", "s.json", "--payload", "p.json", "--format", "yaml"])
    assert caught.value.code == 64
    assert "invalid choice" in capsys.readouterr().err


def test_json_output_matches_library_serialization(tmp_path, capsys):
    schema = {"type": "object", "properties": {"age": {"type": "integer"}}}
    payload = {"age": "not-an-integer"}
    code, captured = _run_validate(tmp_path, capsys, schema, payload, output_format="json")
    parsed = json.loads(captured.out)
    assert code == 1
    assert parsed == validate_payload(payload, schema).to_dict()
    assert captured.err == ""


def test_json_operational_error_is_machine_readable_on_stdout(tmp_path, capsys):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    payload_path = tmp_path / "missing-payload.json"
    code = main([
        "validate", "--schema", str(schema_path), "--payload", str(payload_path), "--format", "json",
    ])
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert code == 3
    assert parsed["error"]["code"] == "payload_file_error"
    assert parsed["error"]["diagnostics"] == []
    assert captured.err == ""


def test_json_payload_root_can_be_an_array(tmp_path, capsys):
    code, captured = _run_validate(tmp_path, capsys, {"type": "array", "items": {"type": "integer"}}, [1, 2])
    assert code == 0
    assert "VALID" in captured.out


def test_text_output_does_not_expose_raw_payload_values(tmp_path, capsys):
    schema = {"type": "object", "properties": {"token": {"type": "integer"}}}
    code, captured = _run_validate(tmp_path, capsys, schema, {"token": "secret-token-sentinel"})
    assert code == 1
    assert "secret-token-sentinel" not in captured.out
    assert "secret-token-sentinel" not in captured.err


def test_unexpected_programming_error_is_not_converted_to_operational_error(tmp_path, monkeypatch):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    payload_path = _write_json(tmp_path / "payload.json", {})

    def raise_programming_error(_payload, _schema):
        raise RuntimeError("unexpected programming defect")

    monkeypatch.setattr(cli, "validate_payload", raise_programming_error)
    with pytest.raises(RuntimeError, match="unexpected programming defect"):
        main(["validate", "--schema", str(schema_path), "--payload", str(payload_path)])


def test_generate_writes_complete_result_and_reports_text_summary(tmp_path, capsys):
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    code, captured, output_path = _run_generate(tmp_path, capsys, schema)
    serialized = json.loads(output_path.read_text(encoding="utf-8"))
    assert code == 0
    assert set(serialized) == {"cases", "limitations"}
    assert serialized["cases"]
    assert all("case_id" in case and "payload" in case and "expected_status" in case for case in serialized["cases"])
    assert "Generated cases:" in captured.out
    assert "Limitations: 0" in captured.out
    assert str(output_path) in captured.out
    assert "Generation: COMPLETE" in captured.out
    assert captured.err == ""


def test_generate_output_is_deterministic_for_same_seed(tmp_path, capsys):
    schema = {"type": "object", "properties": {"mode": {"enum": ["one", "two", "three"]}}, "required": ["mode"]}
    first_code, _, first_path = _run_generate(tmp_path, capsys, schema, seed=17, output_name="first.json")
    second_code, _, second_path = _run_generate(tmp_path, capsys, schema, seed=17, output_name="second.json")
    assert first_code == second_code == 0
    assert first_path.read_bytes() == second_path.read_bytes()


def test_generate_passes_seed_to_generator(tmp_path, capsys, monkeypatch):
    schema = {"type": "object"}
    schema_path = _write_json(tmp_path / "schema.json", schema)
    output_path = tmp_path / "cases.json"
    observed = []
    original = cli.generate_test_cases

    def track_seed(received_schema, *, seed):
        observed.append(seed)
        return original(received_schema, seed=seed)

    monkeypatch.setattr(cli, "generate_test_cases", track_seed)
    for seed in (5, 11):
        main(["generate", "--schema", str(schema_path), "--output", str(output_path), "--seed", str(seed)])
        capsys.readouterr()
    assert observed == [5, 11]


def test_generate_with_limitations_returns_two(tmp_path, capsys):
    code, captured, output_path = _run_generate(
        tmp_path, capsys, {"type": "string", "pattern": "^x$"},
    )
    output = json.loads(output_path.read_text(encoding="utf-8"))
    assert code == 2
    assert output["limitations"]
    assert "Limitations: 0" not in captured.out
    assert "Generation: INCOMPLETE" in captured.out


def test_generated_invalid_cases_do_not_make_generate_exit_one(tmp_path, capsys):
    schema = {"type": "object", "properties": {"required_name": {"type": "string"}}, "required": ["required_name"]}
    code, _, output_path = _run_generate(tmp_path, capsys, schema)
    cases = json.loads(output_path.read_text(encoding="utf-8"))["cases"]
    assert any(case["expected_status"] == "invalid" for case in cases)
    assert code == 0


def test_generate_json_summary_is_machine_readable_and_hides_payloads(tmp_path, capsys):
    schema = {"const": {"token": "generation-private-sentinel"}}
    code, captured, output_path = _run_generate(tmp_path, capsys, schema, output_format="json")
    summary = json.loads(captured.out)
    assert code == 0
    assert summary == {
        "command": "generate",
        "case_count": len(json.loads(output_path.read_text(encoding="utf-8"))["cases"]),
        "limitation_count": 0,
        "output": str(output_path),
        "status": "complete",
    }
    assert "generation-private-sentinel" not in captured.out
    assert captured.err == ""


def test_generate_missing_schema_returns_three(tmp_path, capsys):
    output_path = tmp_path / "cases.json"
    code = main(["generate", "--schema", str(tmp_path / "missing.json"), "--output", str(output_path)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "Unable to read the schema file" in captured.err
    assert not output_path.exists()


def test_generate_malformed_schema_json_returns_three(tmp_path, capsys):
    schema_path = tmp_path / "schema.json"
    schema_path.write_text("{broken", encoding="utf-8")
    code = main(["generate", "--schema", str(schema_path), "--output", str(tmp_path / "cases.json")])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "does not contain valid JSON" in captured.err


def test_generate_schema_definition_error_returns_three(tmp_path, capsys):
    code, captured, output_path = _run_generate(tmp_path, capsys, {"type": "made-up-type"})
    assert code == 3
    assert captured.out == ""
    assert "schema_definition_error" in captured.err
    assert not output_path.exists()


def test_generate_output_write_failure_returns_three_without_success_text(tmp_path, capsys):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    output_directory = tmp_path / "output-directory"
    output_directory.mkdir()
    code = main(["generate", "--schema", str(schema_path), "--output", str(output_directory)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "Unable to write" in captured.err
    assert "Generated cases" not in captured.out


def test_generate_json_operational_error_is_machine_readable(tmp_path, capsys):
    schema_path = tmp_path / "schema.json"
    schema_path.write_text("not-json", encoding="utf-8")
    code = main([
        "generate", "--schema", str(schema_path), "--output", str(tmp_path / "cases.json"), "--format", "json",
    ])
    captured = capsys.readouterr()
    error = json.loads(captured.out)
    assert code == 3
    assert error["error"]["code"] == "schema_json_error"
    assert captured.err == ""


def test_generate_missing_arguments_returns_64(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["generate", "--schema", "schema.json"])
    assert caught.value.code == 64
    assert "usage:" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["generate", "--schema", "schema.json", "--output", "cases.json", "--seed", "not-an-integer"],
    ["generate", "--schema", "schema.json", "--output", "cases.json", "--format", "yaml"],
])
def test_generate_invalid_seed_or_format_returns_64(argv, capsys):
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 64
    assert "usage:" in capsys.readouterr().err


def test_generate_schema_definition_error_in_json_format_returns_json(tmp_path, capsys):
    code, captured, output_path = _run_generate(
        tmp_path, capsys, {"type": "made-up-type"}, output_format="json",
    )
    error = json.loads(captured.out)
    assert code == 3
    assert error["error"]["code"] == "schema_definition_error"
    assert error["error"]["diagnostics"]
    assert captured.err == ""
    assert not output_path.exists()


def test_generate_missing_output_parent_returns_three_without_success_summary(tmp_path, capsys):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})
    output_path = tmp_path / "missing-parent" / "cases.json"
    code = main(["generate", "--schema", str(schema_path), "--output", str(output_path)])
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert str(output_path) in captured.err
    assert "Unable to write" in captured.err


def test_input_file_read_failure_identifies_affected_path(tmp_path, capsys, monkeypatch):
    schema_path = tmp_path / "schema.json"
    schema_path.write_text('{"type":"object"}', encoding="utf-8")
    original_read_text = type(schema_path).read_text

    def fail_read(path, *args, **kwargs):
        if path == schema_path:
            raise PermissionError("controlled read failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(type(schema_path), "read_text", fail_read)
    code = main(["generate", "--schema", str(schema_path), "--output", str(tmp_path / "cases.json")])
    captured = capsys.readouterr()
    assert code == 3
    assert str(schema_path) in captured.err
    assert "Unable to read the schema file" in captured.err
    assert "controlled read failure" not in captured.err


@pytest.mark.parametrize(
    ("argv", "expected_example", "expected_exit_text"),
    [
        (["--help"], "viasocket-devx validate --schema schema.json --payload payload.json", "see each subcommand's --help"),
        (["validate", "--help"], "viasocket-devx validate --schema schema.json --payload payload.json", "2  Validation is incomplete"),
        (["generate", "--help"], "viasocket-devx generate --schema schema.json --output test-cases.json", "2  Generation completed with one or more limitations"),
    ],
)
def test_help_includes_examples_and_command_exit_explanations(argv, expected_example, expected_exit_text, capsys):
    with pytest.raises(SystemExit) as caught:
        main(argv)
    captured = capsys.readouterr()
    assert caught.value.code == 0
    assert expected_example in captured.out
    assert expected_exit_text in captured.out


def test_generate_help_explains_negative_cases_are_expected_output(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["generate", "--help"])
    captured = capsys.readouterr()
    assert caught.value.code == 0
    assert "Generated negative test cases are expected output" in captured.out
    assert "64 Command-line usage error" in captured.out


def test_unexpected_generate_exception_propagates(tmp_path, monkeypatch):
    schema_path = _write_json(tmp_path / "schema.json", {"type": "object"})

    def raise_programming_error(_schema, *, seed=0):
        raise RuntimeError("unexpected generator defect")

    monkeypatch.setattr(cli, "generate_test_cases", raise_programming_error)
    with pytest.raises(RuntimeError, match="unexpected generator defect"):
        main(["generate", "--schema", str(schema_path), "--output", str(tmp_path / "cases.json")])
