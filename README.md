# viaSocket DevX Toolkit

Offline JSON Schema validation and deterministic contract-test generation for integration input payloads, with an adapter for viaSocket action input schemas.

## The problem

Integration action inputs often combine required fields, types, enumerated choices, nested groups, and conditional fields. A payload can be checked before an action runs, but runtime options and dynamically generated fields may not be available from a static schema.

This toolkit helps integration developers inspect and check payload contracts locally. It is intended for engineers building or testing integration inputs, including viaSocket action payloads. It does not connect accounts or run actions.

## Capabilities

- Validates JSON payloads against JSON Schema Draft 2020-12 using `jsonschema`.
- Converts supported viaSocket action input schemas into JSON Schema.
- Reports unsupported schema constraints and adapter limitations as capability diagnostics.
- Generates deterministic candidate, invalid, and conditional test cases from JSON Schema. Generated cases are checked by the validator; bounded candidate search does not prove a schema unsatisfiable.
- Provides local `validate` and `generate` commands.

## Architecture

The reusable validation engine in `src/viasocket_devx/validation.py` works with JSON Schema and does not depend on viaSocket. The adapter in `src/viasocket_devx/adapters/viasocket.py` translates viaSocket source schemas and returns source-aware diagnostics. The generator uses the generic validator to check candidates. The CLI reads local JSON files and delegates to these library APIs.

## Installation

Python 3.10 or later is required (`pyproject.toml` declares `>=3.10`). From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

The `dev` extra installs pytest. The runtime dependency is `jsonschema`. The console entry point is `viasocket-devx`.

## Quick start: validate a payload

Create `schema.json`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "name": { "type": "string" }
  },
  "required": ["name"]
}
```

Create `payload.json`:

```json
{ "name": "Ada" }
```

Run:

```bash
viasocket-devx validate --schema schema.json --payload payload.json
```

Representative output from the current CLI:

```text
VALID
Payload conforms to the schema.
```

For `{ "name": 7 }`, the CLI reports:

```text
INVALID
ERROR type at /name: Value has an unexpected JSON type.
```

The diagnostic describes the type mismatch without printing the raw payload value. Add `--format json` to emit the library's machine-readable `ValidationResult` serialization.

## Generate test cases

Use the same schema:

```bash
viasocket-devx generate --schema schema.json --output test-cases.json --seed 7
```

The output file contains the complete `GenerationResult` serialization: cases, stable case identifiers, descriptions, field paths, payloads, expected statuses, expected diagnostic codes where applicable, and limitations. Cases can include a valid baseline and negative mutations such as a missing required property or incorrect type. Negative cases are expected generator output; they do not make the command fail.

Generation is deterministic: the same schema and seed produce the same cases and serialized output. The default seed is `0`; use `--seed` to select reproducible candidates where the generator has alternatives. A case is labelled `valid` only when the existing validator confirms it valid and complete. Unsupported constraints are reported as limitations, and a bounded search failure is not a proof of unsatisfiability.

Representative text summary:

```text
Generated cases: 3
Limitations: 0
Output: test-cases.json
Generation: COMPLETE
```

## viaSocket schema adapter

`adapt_action_schema(input_schema)` accepts an extracted viaSocket `input_schema` and returns an `AdaptedSchema` containing a JSON Schema document and diagnostics. Forward those diagnostics to both validation and generation so their capability limitations affect completeness:

```python
from viasocket_devx.adapters.viasocket import adapt_action_schema
from viasocket_devx.validation import validate_payload

adapted = adapt_action_schema(action_input_schema)
result = validate_payload(
    input_data,
    adapted.schema,
    schema_diagnostics=adapted.diagnostics,
)
```

The current adapter maps string-like fields (`string`, `markdown`, `aifield`, `date`) to JSON Schema strings; `number` and `boolean` to their JSON types; static dropdown choices to `enum`; multiselect to an array; dictionaries to objects with string-valued additional properties; and input groups to nested objects. Help fields are omitted. Unknown field types and runtime-generated fields are not guessed into detailed contracts.

The supported visibility grammar is deliberately bounded to path equality with a plain string literal:

```text
context?.inputData?.<identifier>(?.<identifier>)* === 'text'
context?.inputData?.<identifier>(?.<identifier>)* === "text"
```

The adapter translates supported conditions to JSON Schema `if`/`then` constraints. For a matching controller value it requires the target field, as specified by this toolkit's contract. Other expressions receive `visibility_condition_unsupported`; they are not evaluated. In particular, truthiness, compound JavaScript expressions, and other runtime behavior are not inferred.

Capability diagnostics are warnings about constraints the offline contract cannot fully represent. Examples include `dynamic_fields_unavailable`, `dynamic_options_unavailable`, `unsupported_field_type`, and `visibility_condition_unsupported`. When passed to the validator, capability diagnostics make a result incomplete; a known payload violation still makes it invalid.

## Real-world schema research

The M9.1 investigation reports a discovery scan of **152 actions** across Slack, HubSpot, Asana, Google Sheets, Google Drive, and Shopify. That discovery scan is research evidence, not an automated scan shipped in this repository, and does not establish compatibility with all 152 actions.

The committed regression corpus is a separate, small sample of **seven action input schemas** across the same six integrations. It is stored under `tests/fixtures/viasocket/`; `manifest.json` records action identifiers, source endpoints, retrieval date, fixture hashes, and expected diagnostics. The sample includes two HubSpot actions, one of which has an empty no-input schema. These snapshots are regression fixtures, not complete coverage of the integrations or their runtime behavior.

## Limitations

- Dynamic fields and dropdown options cannot be resolved offline. Their availability is represented by capability diagnostics.
- JavaScript visibility expressions are never executed. Only the bounded path-to-plain-string equality grammar above is translated.
- JSON Schema validation supports Draft 2020-12 features recognized by the engine; unsupported keywords are reported as capability limitations. Format assertion is not enabled by default.
- The generator is bounded and is not a general JSON Schema solver. Some schemas may yield limitations or no candidate from the supported search.
- The toolkit does not execute viaSocket actions, authenticate, discover schemas remotely, or make network requests. Supply a schema file yourself.

## CLI commands and exit codes

```text
viasocket-devx validate --schema schema.json --payload payload.json [--format text|json]
viasocket-devx generate --schema schema.json --output test-cases.json [--seed INTEGER] [--format text|json]
```

`validate` exit codes:

| Code | Meaning |
|---:|---|
| 0 | Payload valid and validation complete. |
| 1 | At least one known payload violation. This takes precedence if the result is also incomplete. |
| 2 | No known payload violation, but validation is incomplete due to a capability limitation. |
| 3 | File, JSON parsing, or schema-definition operational error. |
| 64 | Command-line usage error. |

`generate` exit codes:

| Code | Meaning |
|---:|---|
| 0 | Generation completed without limitations. |
| 2 | Generation completed with one or more limitations. |
| 3 | File, JSON parsing, or schema-definition operational error. |
| 64 | Command-line usage error. |

Use `viasocket-devx --help`, `viasocket-devx validate --help`, and `viasocket-devx generate --help` for argument details. Successful `validate --format json` output is a `ValidationResult`; `generate --format json` prints a concise summary while the output file contains the full `GenerationResult`. Operational errors in JSON mode are JSON on stdout; usage errors remain argparse text on stderr.

## Run tests

Install the development extra, then run from the repository root:

```bash
python -m pytest -q
```

The test suite uses local schemas, payloads, and committed fixtures. It does not require credentials or execute customer workflows.

## Project status and future direction

The project currently includes the library validator, viaSocket adapter, deterministic generator, and local validate/generate CLI. The current suite contains 280 tests. Real-schema research has identified unsupported dynamic fields and visibility expressions; those are surfaced rather than silently treated as fully understood.

Future work should be driven by additional real-schema evidence and focused compatibility tests. Broader visibility grammar, schema discovery, and other extensions are not claimed by the current implementation.
