"""Command-line interface for local viaSocket DevX Toolkit operations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from viasocket_devx.diagnostics import SchemaDefinitionError
from viasocket_devx.generators import generate_test_cases
from viasocket_devx.validation import validate_payload


class _ArgumentParser(argparse.ArgumentParser):
    """Argument parser using the CLI's documented usage-error status."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(64, f"{self.prog}: error: {message}\n")


class _OperationalError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message


def _read_json_file(path: str, *, label: str) -> object:
    try:
        contents = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise _OperationalError(
            f"{label}_file_error",
            f"Unable to read the {label} file at {path}.",
        ) from None
    try:
        return json.loads(contents)
    except json.JSONDecodeError:
        raise _OperationalError(
            f"{label}_json_error",
            f"The {label} file at {path} does not contain valid JSON.",
        ) from None


def _instance_path(path: tuple[str | int, ...] | None) -> str:
    if not path:
        return "/<root>"
    escaped = (str(part).replace("~", "~0").replace("/", "~1") for part in path)
    return "/" + "/".join(escaped)


def _diagnostic_text(diagnostic: object) -> str:
    severity = getattr(diagnostic, "severity", "error").upper()
    code = getattr(diagnostic, "code", "diagnostic")
    message = getattr(diagnostic, "message", "Validation diagnostic.")
    path = _instance_path(getattr(diagnostic, "instance_path", None))
    return f"{severity} {code} at {path}: {message}"


def _write_error(output_format: str, error: _OperationalError, diagnostics: tuple[object, ...] = ()) -> None:
    serialized_diagnostics = [item.to_dict() for item in diagnostics]
    if output_format == "json":
        print(json.dumps({
            "error": {
                "code": error.code,
                "message": error.message,
                "diagnostics": serialized_diagnostics,
            }
        }, ensure_ascii=False))
        return
    print(f"ERROR {error.code}: {error.message}", file=sys.stderr)
    for diagnostic in diagnostics:
        print(_diagnostic_text(diagnostic), file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="viasocket-devx",
        description="Validate local integration payloads and generate contract test cases offline.",
        epilog=(
            "Examples (using local JSON files):\n"
            "  viasocket-devx validate --schema schema.json --payload payload.json\n"
            "  viasocket-devx generate --schema schema.json --output test-cases.json --seed 7\n\n"
            "Exit codes are command-specific; see each subcommand's --help. Usage errors (64) are written to stderr, "
            "even when --format json is supplied."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)
    validate_parser = commands.add_parser(
        "validate",
        help="Validate a local JSON payload against a JSON Schema.",
        description="Validate a local JSON payload against a JSON Schema without executing an integration.",
        epilog=(
            "Example:\n"
            "  viasocket-devx validate --schema schema.json --payload payload.json\n\n"
            "Exit codes:\n"
            "  0  Payload is valid.\n"
            "  1  Payload is invalid.\n"
            "  2  Validation is incomplete because a capability is unsupported.\n"
            "  3  Operational or schema-definition error.\n"
            "  64 Command-line usage error (written to stderr, including with --format json)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    validate_parser.add_argument("--schema", required=True, help="Path to a JSON Schema JSON file.")
    validate_parser.add_argument("--payload", required=True, help="Path to a JSON payload file.")
    validate_parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format (default: text).")

    generate_parser = commands.add_parser(
        "generate",
        help="Generate local contract test cases from a JSON Schema.",
        description="Generate deterministic candidate and negative test cases from a local JSON Schema.",
        epilog=(
            "Example:\n"
            "  viasocket-devx generate --schema schema.json --output test-cases.json --seed 7\n\n"
            "Exit codes:\n"
            "  0  Generation completed without limitations.\n"
            "  2  Generation completed with one or more limitations.\n"
            "  3  Operational or schema-definition error.\n"
            "  64 Command-line usage error (written to stderr, including with --format json).\n"
            "Generated negative test cases are expected output and do not mean generation failed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    generate_parser.add_argument("--schema", required=True, help="Path to a JSON Schema JSON file.")
    generate_parser.add_argument("--output", required=True, help="Path for the generated test-case JSON file.")
    generate_parser.add_argument("--seed", type=int, default=0, help="Deterministic candidate seed (default: 0).")
    generate_parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format (default: text).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its documented status code."""
    args = _build_parser().parse_args(argv)
    try:
        schema = _read_json_file(args.schema, label="schema")
        if args.command == "validate":
            payload = _read_json_file(args.payload, label="payload")
            result = validate_payload(payload, schema)
        else:
            result = generate_test_cases(schema, seed=args.seed)
    except _OperationalError as error:
        _write_error(args.format, error)
        return 3
    except SchemaDefinitionError as error:
        _write_error(
            args.format,
            _OperationalError("schema_definition_error", "The schema definition could not be validated."),
            error.diagnostics,
        )
        return 3

    if args.command == "validate":
        if args.format == "json":
            print(json.dumps(result.to_dict(), ensure_ascii=False))
        else:
            print(result.status.upper())
            if result.diagnostics:
                for diagnostic in result.diagnostics:
                    print(_diagnostic_text(diagnostic))
            else:
                print("Payload conforms to the schema.")

        if result.status == "invalid":
            return 1
        if result.status == "incomplete":
            return 2
        return 0

    serialized = json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    try:
        Path(args.output).write_text(serialized, encoding="utf-8")
    except (OSError, UnicodeError):
        _write_error(
            args.format,
            _OperationalError(
                "output_file_error",
                f"Unable to write the generated test-case file at {args.output}.",
            ),
        )
        return 3

    limitation_count = len(result.limitations)
    summary_status = "incomplete" if limitation_count else "complete"
    if args.format == "json":
        print(json.dumps({
            "command": "generate",
            "case_count": len(result.cases),
            "limitation_count": limitation_count,
            "output": args.output,
            "status": summary_status,
        }, ensure_ascii=False))
    else:
        print(f"Generated cases: {len(result.cases)}")
        print(f"Limitations: {limitation_count}")
        print(f"Output: {args.output}")
        print(f"Generation: {summary_status.upper()}")
    return 2 if limitation_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
