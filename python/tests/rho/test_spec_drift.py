"""Checks the hand-written Rho models against the checked-in OpenAPI spec.

If Rho changes the spec and ``fixtures/rho/openapi.yaml`` is refreshed, this test fails
until the models are updated: a missing property, a changed required-ness, a type
mismatch or a changed enum all fail.
"""

from __future__ import annotations

import types
import typing
from datetime import date, datetime
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from tally.models.money import Money
from tally.rho.models import SPEC_ENUMS, SPEC_MODELS, UNDOCUMENTED_FIELDS
from tests.conftest import SPEC_PATH

SPEC = yaml.safe_load(SPEC_PATH.read_text())
SCHEMAS: dict[str, Any] = SPEC["components"]["schemas"]


def _ref_name(prop: dict[str, Any]) -> str | None:
    if "$ref" in prop:
        return str(prop["$ref"]).rsplit("/", 1)[-1]
    for part in prop.get("allOf", []):
        if "$ref" in part:
            return str(part["$ref"]).rsplit("/", 1)[-1]
    return None


def _strip_optional(annotation: Any) -> tuple[Any, bool]:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return args[0], len(args) < len(typing.get_args(annotation))
    return annotation, False


_SCALARS: dict[tuple[str, str | None], type] = {
    ("string", None): str,
    ("string", "uuid"): str,
    ("string", "uri"): str,
    ("string", "email"): str,
    ("string", "date-time"): datetime,
    ("string", "date"): date,
    ("integer", None): int,
    ("boolean", None): bool,
}


def _ref_annotation(ref: str) -> Any:
    """Expected annotation for a $ref'd schema; ``dict`` means a raw object is accepted."""
    if ref == "Money":
        return Money
    if "enum" in SCHEMAS[ref]:
        return str
    return SPEC_MODELS.get(ref, dict)


def _compatible(prop: dict[str, Any], annotation: Any) -> bool:
    ann, _ = _strip_optional(annotation)
    ref = _ref_name(prop)
    if ref is not None:
        expected = _ref_annotation(ref)
        if expected is dict:
            return typing.get_origin(ann) is dict
        return bool(ann is expected)
    kind = prop.get("type")
    if kind == "array":
        if typing.get_origin(ann) is not list:
            return False
        (item_ann,) = typing.get_args(ann)
        return _compatible(prop["items"], item_ann)
    if kind == "object":
        return typing.get_origin(ann) is dict
    return bool(_SCALARS.get((str(kind), prop.get("format"))) is ann)


@pytest.mark.parametrize("schema_name", sorted(SPEC_MODELS))
def test_model_matches_spec(schema_name: str) -> None:
    model: type[BaseModel] = SPEC_MODELS[schema_name]
    schema = SCHEMAS[schema_name]
    props: dict[str, Any] = schema.get("properties", {})
    required = set(schema.get("required", []))
    fields = model.model_fields
    extra = set(UNDOCUMENTED_FIELDS.get(schema_name, {}))

    missing = set(props) - set(fields)
    assert not missing, f"{schema_name}: spec properties not modelled: {sorted(missing)}"
    unknown = set(fields) - set(props) - extra
    assert not unknown, f"{schema_name}: model fields not in spec: {sorted(unknown)}"

    for name, prop in props.items():
        info = fields[name]
        _, optional = _strip_optional(info.annotation)
        nullable = bool(prop.get("nullable")) or any(
            p.get("nullable") for p in prop.get("allOf", []) if isinstance(p, dict)
        )
        if name in required:
            assert info.is_required(), f"{schema_name}.{name} is required in the spec"
            assert optional == nullable, f"{schema_name}.{name}: nullability differs from spec"
        else:
            assert not info.is_required(), f"{schema_name}.{name} is optional in the spec"
        assert _compatible(prop, info.annotation), (
            f"{schema_name}.{name}: annotation {info.annotation} does not match spec {prop}"
        )


@pytest.mark.parametrize("enum_name", sorted(SPEC_ENUMS))
def test_enum_values_match_spec(enum_name: str) -> None:
    assert tuple(SCHEMAS[enum_name]["enum"]) == SPEC_ENUMS[enum_name]


def test_money_schema_is_integer_minor_units() -> None:
    money = SCHEMAS["Money"]
    assert money["properties"]["amount"]["type"] == "integer"
    assert set(money["required"]) == {"amount", "currency"}
