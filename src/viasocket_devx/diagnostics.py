"""Immutable diagnostics and validation result models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, TypeAlias

DiagnosticCategory: TypeAlias = Literal["payload", "schema", "adapter", "capability"]
DiagnosticSeverity: TypeAlias = Literal["error", "warning"]
ValueType: TypeAlias = Literal["null", "boolean", "integer", "number", "string", "array", "object", "unknown"]
PathPart: TypeAlias = str | int


@dataclass(frozen=True)
class Diagnostic:
    """A stable, serializable diagnostic.

    Privacy is a producer-side contract: ``actual`` may contain only a JSON type
    descriptor, never an instance value; ``expected`` must be a static,
    schema-derived description, never a copied payload value; and ``message``
    must be static and must never interpolate raw payload values. This model
    cannot reliably detect or sanitize sensitive content embedded in strings.
    Future validator code must follow this contract when constructing diagnostics.
    """

    category: DiagnosticCategory
    code: str
    severity: DiagnosticSeverity
    message: str
    instance_path: tuple[PathPart, ...] | None = None
    schema_path: tuple[PathPart, ...] | None = None
    source_path: tuple[PathPart, ...] | None = None
    expected: str | None = None
    actual: ValueType | None = None

    def __post_init__(self) -> None:
        if self.category not in ("payload", "schema", "adapter", "capability"):
            raise ValueError(f"Unsupported diagnostic category: {self.category!r}")
        if self.severity not in ("error", "warning"):
            raise ValueError(f"Unsupported diagnostic severity: {self.severity!r}")
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("Diagnostic code must be a non-empty string")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("Diagnostic message must be a non-empty string")
        for name in ("instance_path", "schema_path", "source_path"):
            path = getattr(self, name)
            if path is not None:
                if not isinstance(path, tuple):
                    raise TypeError(f"{name} must be a tuple or None")
                if any(not isinstance(part, (str, int)) or isinstance(part, bool) for part in path):
                    raise TypeError(f"{name} parts must be strings or integer indexes")
        if self.expected is not None and not isinstance(self.expected, str):
            raise TypeError("expected must be a static descriptive string or None")
        if self.actual is not None:
            if not isinstance(self.actual, str):
                raise TypeError("actual must be a JSON value type descriptor or None")
            if self.actual not in (
                "null", "boolean", "integer", "number", "string", "array", "object", "unknown"
            ):
                raise ValueError("actual must be a JSON value type descriptor or None")

    def to_dict(self) -> dict[str, object]:
        """Return a deterministic JSON-compatible representation with every field present."""
        return {
            "category": self.category,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "instance_path": list(self.instance_path) if self.instance_path is not None else None,
            "schema_path": list(self.schema_path) if self.schema_path is not None else None,
            "source_path": list(self.source_path) if self.source_path is not None else None,
            "expected": self.expected,
            "actual": self.actual,
        }


def _path_sort_key(path: tuple[PathPart, ...] | None) -> tuple[object, ...]:
    """Build a comparable path key that safely orders mixed strings and indexes."""
    if path is None:
        return (0,)
    tagged_parts = tuple((0, part) if isinstance(part, str) else (1, part) for part in path)
    return (1, tagged_parts)


def _sort_diagnostics(diagnostics: Iterable[Diagnostic]) -> tuple[Diagnostic, ...]:
    """Return diagnostics in stable order, including deterministic tie-breakers."""
    return tuple(sorted(
        diagnostics,
        key=lambda item: (
            _path_sort_key(item.instance_path),
            item.category,
            item.code,
            _path_sort_key(item.schema_path),
            _path_sort_key(item.source_path),
            item.severity,
            item.message,
            item.expected or "",
            item.actual or "",
        ),
    ))


def _diagnostic_tuple(diagnostics: Iterable[Diagnostic], *, allow_empty: bool = True) -> tuple[Diagnostic, ...]:
    result = tuple(diagnostics)
    if not allow_empty and not result:
        raise ValueError("At least one diagnostic is required")
    if any(not isinstance(item, Diagnostic) for item in result):
        raise TypeError("diagnostics must contain only Diagnostic instances")
    return _sort_diagnostics(result)


@dataclass(frozen=True, init=False)
class ValidationResult:
    """Immutable validation outcome; status and completeness are derived from diagnostics."""

    diagnostics: tuple[Diagnostic, ...]

    def __init__(self, diagnostics: Iterable[Diagnostic] = ()) -> None:
        items = _diagnostic_tuple(diagnostics)
        fatal_categories = {item.category for item in items} & {"schema", "adapter"}
        if fatal_categories:
            raise ValueError(
                "Schema and adapter failures must be raised as their dedicated exceptions"
            )
        object.__setattr__(self, "diagnostics", items)

    @property
    def status(self) -> Literal["valid", "invalid", "incomplete"]:
        if any(item.category == "payload" and item.severity == "error" for item in self.diagnostics):
            return "invalid"
        if not self.is_complete:
            return "incomplete"
        return "valid"

    @property
    def is_valid(self) -> bool:
        return self.status == "valid"

    @property
    def is_complete(self) -> bool:
        return not any(item.category == "capability" for item in self.diagnostics)

    def to_dict(self) -> dict[str, object]:
        """Return a deterministic JSON-compatible representation of this result."""
        return {
            "status": self.status,
            "is_valid": self.is_valid,
            "is_complete": self.is_complete,
            "diagnostics": [item.to_dict() for item in self.diagnostics],
        }


class SchemaDefinitionError(Exception):
    """A fatal schema-definition error, retaining diagnostics without formatting their contents."""

    def __init__(self, diagnostics: Iterable[Diagnostic]) -> None:
        items = _diagnostic_tuple(diagnostics, allow_empty=False)
        if any(item.category != "schema" for item in items):
            raise ValueError("SchemaDefinitionError accepts only schema diagnostics")
        self._diagnostics = items
        super().__init__("Invalid JSON Schema definition")

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        return self._diagnostics


class SchemaAdapterError(Exception):
    """A fatal source-schema adaptation error; partial schemas are never attached."""

    def __init__(self, diagnostics: Iterable[Diagnostic]) -> None:
        items = _diagnostic_tuple(diagnostics, allow_empty=False)
        if any(item.category != "adapter" for item in items):
            raise ValueError("SchemaAdapterError accepts only adapter diagnostics")
        self._diagnostics = items
        super().__init__("Unable to adapt the source schema")

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        return self._diagnostics
