"""Offline JSON Schema Draft 2020-12 payload validation."""

from __future__ import annotations

import re
from typing import Iterable, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError as JsonSchemaDefinitionError
from referencing import Registry
from referencing.exceptions import Unresolvable

from viasocket_devx.diagnostics import Diagnostic, SchemaDefinitionError, ValidationResult

JsonType = Literal["null", "boolean", "integer", "number", "string", "array", "object", "unknown"]


_SAFE_MESSAGES = {
    "required": "Object is missing a required property.",
    "type": "Value has an unexpected JSON type.",
    "enum": "Value is not one of the values declared by the schema.",
    "const": "Value does not match the constant declared by the schema.",
    "minimum": "Number is below the minimum declared by the schema.",
    "maximum": "Number is above the maximum declared by the schema.",
    "exclusiveMinimum": "Number does not exceed the exclusive minimum declared by the schema.",
    "exclusiveMaximum": "Number does not fall below the exclusive maximum declared by the schema.",
    "minLength": "String is shorter than the minimum declared by the schema.",
    "maxLength": "String is longer than the maximum declared by the schema.",
    "minItems": "Array has fewer items than the minimum declared by the schema.",
    "maxItems": "Array has more items than the maximum declared by the schema.",
    "uniqueItems": "Array contains duplicate items.",
    "minProperties": "Object has fewer properties than the minimum declared by the schema.",
    "maxProperties": "Object has more properties than the maximum declared by the schema.",
    "additionalProperties": "Object contains a property not allowed by the schema.",
    "pattern": "String does not match the pattern declared by the schema.",
    "format": "Value does not match the format declared by the schema.",
    "multipleOf": "Number does not satisfy the multiple constraint declared by the schema.",
    "contains": "Array does not contain an item matching the schema.",
    "dependentRequired": "Object is missing a property required by another property.",
    "propertyNames": "A property name does not satisfy the schema.",
    "false schema": "Value is rejected by the schema.",
    "anyOf": "Value does not match any allowed schema alternative.",
    "oneOf": "Value does not match exactly one schema alternative.",
    "allOf": "Value does not satisfy every required schema alternative.",
    "not": "Value matches a schema that is explicitly disallowed.",
    "if": "Value does not satisfy the applicable conditional schema.",
}

_SAFE_EXPECTED = {
    "required": "the required properties declared by the schema",
    "type": "the JSON type declared by the schema",
    "enum": "one of the values declared by the schema",
    "const": "the constant declared by the schema",
    "minimum": "the schema's minimum bound",
    "maximum": "the schema's maximum bound",
    "exclusiveMinimum": "the schema's exclusive minimum bound",
    "exclusiveMaximum": "the schema's exclusive maximum bound",
    "additionalProperties": "no properties beyond those declared by the schema",
    "anyOf": "at least one schema alternative",
    "oneOf": "exactly one schema alternative",
    "allOf": "every schema alternative",
}

# Draft 2020-12 vocabularies supported by this engine. The optional
# format-assertion vocabulary is intentionally unsupported because format
# checking is not enabled.
_SUPPORTED_VOCABULARIES = frozenset({
    "https://json-schema.org/draft/2020-12/vocab/core",
    "https://json-schema.org/draft/2020-12/vocab/applicator",
    "https://json-schema.org/draft/2020-12/vocab/unevaluated",
    "https://json-schema.org/draft/2020-12/vocab/validation",
    "https://json-schema.org/draft/2020-12/vocab/meta-data",
    "https://json-schema.org/draft/2020-12/vocab/format-annotation",
    "https://json-schema.org/draft/2020-12/vocab/content",
})
_KNOWN_CORE_KEYWORDS = frozenset({
    "$schema", "$id", "$ref", "$anchor", "$dynamicRef", "$dynamicAnchor",
    "$vocabulary", "$comment", "$defs",
})
_KNOWN_ANNOTATION_KEYWORDS = frozenset({
    "title", "description", "default", "deprecated", "readOnly", "writeOnly",
    "examples", "contentEncoding", "contentMediaType", "contentSchema",
})
_KNOWN_KEYWORDS = (
    frozenset(Draft202012Validator.VALIDATORS)
    | _KNOWN_CORE_KEYWORDS
    | _KNOWN_ANNOTATION_KEYWORDS
    | frozenset({"definitions", "then", "else", "minContains", "maxContains"})
)

# Only these Draft 2020-12 locations contain subschemas. Values beneath
# const, enum, default, examples, and other data-bearing keywords are not walked.
_SCHEMA_MAP_KEYWORDS = frozenset({
    "properties", "patternProperties", "dependentSchemas", "$defs", "definitions",
})
_SCHEMA_SINGLE_KEYWORDS = frozenset({
    "additionalProperties", "unevaluatedProperties", "propertyNames", "items",
    "contains", "not", "if", "then", "else", "contentSchema", "unevaluatedItems",
})
_SCHEMA_ARRAY_KEYWORDS = frozenset({"prefixItems", "allOf", "anyOf", "oneOf"})


def _json_type(value: object) -> JsonType:
    """Describe only the JSON type of a value, never its contents."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "integer" if value.is_integer() else "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _schema_definition_error(
    code: str,
    message: str,
    *,
    schema_path: tuple[str | int, ...] | None = None,
) -> SchemaDefinitionError:
    return SchemaDefinitionError((
        Diagnostic(
            category="schema",
            code=code,
            severity="error",
            message=message,
            schema_path=schema_path,
            expected="a valid, resolvable JSON Schema Draft 2020-12 document",
        ),
    ))


def _check_supported_dialect_and_vocabularies(schema: dict[str, object]) -> None:
    dialect = schema.get("$schema")
    supported_dialect = Draft202012Validator.META_SCHEMA["$id"]
    if isinstance(dialect, str) and dialect != supported_dialect:
        raise _schema_definition_error(
            "unsupported_dialect",
            "Only JSON Schema Draft 2020-12 is supported.",
            schema_path=("$schema",),
        )

    vocabularies = schema.get("$vocabulary")
    if isinstance(vocabularies, dict):
        for uri, required in vocabularies.items():
            if required is True and uri not in _SUPPORTED_VOCABULARIES:
                path = ("$vocabulary", uri) if isinstance(uri, str) else ("$vocabulary",)
                raise _schema_definition_error(
                    "unsupported_vocabulary",
                    "Schema requires a vocabulary that this validator does not support.",
                    schema_path=path,
                )


def _schema_capability_diagnostics(schema: dict[str, object]) -> tuple[Diagnostic, ...]:
    diagnostics: list[Diagnostic] = []

    def visit(node: object, path: tuple[str | int, ...]) -> None:
        if not isinstance(node, dict):
            return

        for keyword in node:
            if keyword not in _KNOWN_KEYWORDS:
                keyword_path = path + (keyword,) if isinstance(keyword, (str, int)) else path
                diagnostics.append(Diagnostic(
                    category="capability",
                    code="unknown_schema_keyword",
                    severity="warning",
                    message="Schema contains a keyword whose constraints were not evaluated.",
                    schema_path=keyword_path,
                    expected="a recognized JSON Schema Draft 2020-12 keyword",
                ))

        for keyword in _SCHEMA_MAP_KEYWORDS:
            children = node.get(keyword)
            if isinstance(children, dict):
                for name, child in children.items():
                    if isinstance(name, (str, int)):
                        visit(child, path + (keyword, name))

        for keyword in _SCHEMA_SINGLE_KEYWORDS:
            if keyword in node:
                visit(node[keyword], path + (keyword,))

        for keyword in _SCHEMA_ARRAY_KEYWORDS:
            children = node.get(keyword)
            if isinstance(children, list):
                for index, child in enumerate(children):
                    visit(child, path + (keyword, index))

    visit(schema, ())
    return tuple(diagnostics)


def _payload_diagnostic(error: object) -> Diagnostic:
    keyword = getattr(error, "validator", None)
    code = keyword if isinstance(keyword, str) and keyword else "validation"
    message = _SAFE_MESSAGES.get(code, "Value does not satisfy a constraint declared by the schema.")
    expected = _SAFE_EXPECTED.get(code, "the constraint declared by the schema")
    instance = getattr(error, "instance", None)
    return Diagnostic(
        category="payload",
        code=code,
        severity="error",
        message=message,
        instance_path=tuple(getattr(error, "absolute_path", ())),
        schema_path=tuple(getattr(error, "absolute_schema_path", ())),
        expected=expected,
        actual=_json_type(instance),
    )


def validate_payload(
    payload: object,
    schema: dict[str, object],
    *,
    schema_diagnostics: Iterable[Diagnostic] = (),
) -> ValidationResult:
    """Validate a payload offline against a JSON Schema Draft 2020-12 object.

    Error messages and descriptors are static and never include instance values.
    Local references resolve against the supplied schema document. The registry
    has no network retrieval callback, so external references are never fetched.

    ``schema_diagnostics`` accepts capability diagnostics produced while adapting
    the source schema. Non-iterable input or non-Diagnostic entries raise
    ``TypeError``; diagnostics outside the capability category raise
    ``ValueError``. Supplied diagnostics are preserved, including duplicates.
    """
    if not isinstance(schema, dict):
        raise _schema_definition_error(
            "invalid_schema",
            "Schema must be a JSON Schema object.",
        )

    _check_supported_dialect_and_vocabularies(schema)

    try:
        Draft202012Validator.check_schema(schema)
    except JsonSchemaDefinitionError as error:
        schema_path = tuple(getattr(error, "absolute_path", ()))
        raise _schema_definition_error(
            "invalid_schema",
            "Schema is not a valid JSON Schema Draft 2020-12 document.",
            schema_path=schema_path,
        ) from None

    try:
        validator = Draft202012Validator(schema, registry=Registry())
        errors = tuple(validator.iter_errors(payload))
    except Unresolvable:
        raise _schema_definition_error(
            "unresolved_reference",
            "A schema reference could not be resolved from the supplied document; external retrieval is disabled.",
        ) from None
    except re.error:
        raise _schema_definition_error(
            "invalid_schema_pattern",
            "Schema contains a malformed regular expression.",
        ) from None

    try:
        supplied_diagnostics = tuple(schema_diagnostics)
    except TypeError:
        raise TypeError("schema_diagnostics must be an iterable of Diagnostic instances") from None
    for diagnostic in supplied_diagnostics:
        if not isinstance(diagnostic, Diagnostic):
            raise TypeError("schema_diagnostics must contain only Diagnostic instances")
        if diagnostic.category != "capability":
            raise ValueError("schema_diagnostics accepts only capability diagnostics")

    diagnostics = [_payload_diagnostic(error) for error in errors]
    diagnostics.extend(_schema_capability_diagnostics(schema))
    diagnostics.extend(supplied_diagnostics)
    return ValidationResult(diagnostics)
