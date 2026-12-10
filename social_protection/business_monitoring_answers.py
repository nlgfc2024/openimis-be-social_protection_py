"""Validate and normalize Business Monitoring submission answers."""

import re
from decimal import Decimal, InvalidOperation, localcontext

from django.core.exceptions import ValidationError

from social_protection.business_monitoring_config import NUMERIC_TYPES


def _numeric_value(kind, value):
    if kind == "integer":
        if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,30}", value):
            value = int(value)
        if type(value) is not int or not -(10**30) < value < 10**30:
            raise ValueError("Enter a whole number with at most 30 digits.")
        return value
    try:
        number = Decimal(str(value))
        if (
            not number.is_finite()
            or len(number.as_tuple().digits) > 30
            or not -30 <= number.adjusted() <= 29
        ):
            raise InvalidOperation
    except InvalidOperation:
        raise ValueError("Enter a finite decimal with at most 30 significant digits.") from None
    return number


def _validate_value(field, value):
    kind = field["type"]
    if kind in NUMERIC_TYPES:
        value = _numeric_value(kind, value)
        for bound, fails in (("min", lambda x, y: x < y), ("max", lambda x, y: x > y)):
            if bound in field and fails(value, Decimal(str(field[bound]))):
                raise ValueError(f"Value must satisfy {bound} {field[bound]}.")
        return str(value) if kind == "decimal" else value
    if kind == "boolean" and type(value) is bool:
        return value
    if kind == "text" and isinstance(value, str) and value.strip():
        return value.strip()
    if kind == "choice" and isinstance(value, str) and value in field["choices"]:
        return value
    if kind == "multichoice" and isinstance(value, list) and value:
        if all(isinstance(item, str) and item in field["choices"] for item in value):
            if len(set(value)) == len(value):
                return value
    raise ValueError("Enter a value matching the configured field type and choices.")


def validate_monitoring_answers(fields, submitted):
    if not isinstance(submitted, dict):
        raise ValidationError({"answers": "Answers must be an object keyed by field name."})
    unknown = submitted.keys() - {field["key"] for field in fields}
    if unknown:
        raise ValidationError({"answers": "The submission contains unknown fields."})

    answers = {}
    errors = {}
    for field in fields:
        key = field["key"]
        condition = field.get("visible_if")
        value = submitted.get(key)
        if condition and answers.get(condition["field"]) != condition["equals"]:
            if key in submitted:
                errors[key] = "This field is hidden."
            continue
        try:
            operands = field.get("difference") or field.get("sum")
            if operands:
                if key in submitted:
                    raise ValueError("This field is calculated by MIS.")
                if any(operand not in answers for operand in operands):
                    continue
                with localcontext() as context:
                    context.prec = 100
                    values = [_numeric_value(field["type"], answers[operand]) for operand in operands]
                    value = values[0] - values[1] if "difference" in field else sum(values)
            if value is None:
                if field.get("required", False):
                    raise ValueError("This field is required.")
                continue
            answers[key] = _validate_value(field, value)
        except ValueError as error:
            errors[key] = str(error)

    if errors:
        raise ValidationError(errors)
    return answers
