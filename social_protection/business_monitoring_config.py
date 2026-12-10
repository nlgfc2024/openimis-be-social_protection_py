"""Programme-specific Business Monitoring form definitions."""

import hashlib
import json
import math
import re

from django.core.exceptions import ValidationError


FIELD_TYPES = {"boolean", "integer", "decimal", "text", "choice", "multichoice"}
NUMERIC_TYPES = {"integer", "decimal"}
FIELD_PROPERTIES = {"key", "label", "type", "required", "unit", "min", "max", "choices", "visible_if", "difference", "sum"}


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _matches_condition_type(field, value):
    field_type = field["type"]
    if field_type == "boolean":
        return type(value) is bool
    if field_type == "choice":
        return isinstance(value, str) and value in field["choices"]
    return False


def _validate_field(field, earlier, path):
    def fail(message):
        raise ValidationError({"config": f"{path}: {message}"})

    if not isinstance(field, dict) or field.keys() - FIELD_PROPERTIES:
        fail("Use only supported field properties.")
    key = field.get("key")
    if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
        fail("Key must start with a lowercase letter and contain up to 64 letters, digits or underscores.")
    if key in earlier:
        fail(f"Duplicate field key {key!r}.")
    field_type = field.get("type")
    if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
        fail(f"Type must be one of {', '.join(sorted(FIELD_TYPES))}.")
    if not _is_text(field.get("label")):
        fail("A label is required.")
    if type(field.get("required", False)) is not bool:
        fail("Required must be true or false.")
    if "unit" in field and not _is_text(field["unit"]):
        fail("Unit must be non-empty text.")

    for bound in ("min", "max"):
        if bound in field:
            value = field[bound]
            if (
                field_type not in NUMERIC_TYPES or not _is_number(value)
                or (field_type == "integer" and type(value) is not int)
            ):
                fail(f"{bound} must be a valid number for this field type.")
    if "min" in field and "max" in field and field["min"] > field["max"]:
        fail("Minimum cannot exceed maximum.")

    if field_type in {"choice", "multichoice"}:
        choices = field.get("choices")
        if not isinstance(choices, list) or not choices or not all(map(_is_text, choices)):
            fail("Provide a non-empty list of choices.")
        if len(choices) != len(set(choices)):
            fail("Choices must be unique.")
    elif "choices" in field:
        fail("Only choice fields can define choices.")

    if "visible_if" in field:
        condition = field["visible_if"]
        if not isinstance(condition, dict) or set(condition) != {"field", "equals"}:
            fail("visible_if must contain field and equals.")
        dependency = condition["field"]
        if not isinstance(dependency, str) or dependency not in earlier:
            fail("The visibility condition must reference an earlier field.")
        if not _matches_condition_type(earlier[dependency], condition["equals"]):
            fail("The condition must match an earlier Boolean field or one of its choices.")

    operations = {"difference", "sum"} & field.keys()
    if operations:
        operation = next(iter(operations))
        operands = field[operation]
        operand_types = {"integer"} if field_type == "integer" else NUMERIC_TYPES
        if (
            len(operations) > 1 or field_type not in NUMERIC_TYPES or field.get("required", False)
            or not isinstance(operands, list) or len(operands) < 2
            or (operation == "difference" and len(operands) != 2)
            or any(
                not isinstance(operand, str) or operand not in earlier
                or earlier[operand]["type"] not in operand_types
                for operand in operands
            )
        ):
            fail("Use one calculation with earlier numeric fields. A difference requires exactly two operands.")

    earlier[key] = field


def validate_monitoring_configuration(config, known_codes=None):
    if not isinstance(config, dict) or set(config) != {"programmes"} or not isinstance(config["programmes"], dict):
        raise ValidationError({"config": "business_monitoring must contain a programmes object."})
    programmes = config["programmes"]
    for code, form in programmes.items():
        path = f"business_monitoring.programmes.{code}"
        if not _is_text(code) or code != code.strip() or len(code) > 9:
            raise ValidationError({"config": f"{path}: Use an exact Benefit Plan code."})
        if known_codes is not None and code not in known_codes:
            raise ValidationError({"config": f"{path}: No active Benefit Plan has this code."})
        if not isinstance(form, dict) or set(form) != {"fields"} or not isinstance(form["fields"], list) or not form["fields"]:
            raise ValidationError({"config": f"{path}: Provide a non-empty fields list in display order."})
        earlier = {}
        for index, field in enumerate(form["fields"], start=1):
            _validate_field(field, earlier, f"{path}.fields[{index}]")


def effective_monitoring_form(configuration, programme_code):
    form = configuration["programmes"].get(programme_code)
    if form is None:
        return None
    payload = {"programme_code": programme_code, **form}
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {**payload, "version": hashlib.sha256(serialized.encode("utf-8")).hexdigest()}
