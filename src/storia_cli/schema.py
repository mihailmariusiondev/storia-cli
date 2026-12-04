"""Validate the subset of the public response contract that Storia reads."""
import json
import re
from functools import lru_cache
from importlib.resources import files

from .transport import Failure

TYPES = {
    "object": dict, "array": list, "string": str, "integer": int,
    "number": (int, float), "boolean": bool, "null": type(None),
}


@lru_cache(maxsize=2)
def schema(kind):
    return json.loads(files(__package__).joinpath("shapes.json").read_text(encoding="utf-8"))["$defs"][kind]


def drift(command, field, problem):
    return Failure(4, "drift", f"storia {command}: {field} {problem}.",
                   "Report the named field and command to the CLI maintainer.")


def check_value(value, rule, command, field):
    if "anyOf" in rule:
        for variant in rule["anyOf"]:
            try:
                check_value(value, variant, command, field)
            except Failure:
                continue
            return
        raise drift(command, field, "has an invalid value")
    types = rule.get("type", ())
    if isinstance(types, str):
        types = [types]
    accepted = [TYPES[name] for name in types]
    if types and not any(type(value) in (kind if isinstance(kind, tuple) else (kind,)) for kind in accepted):
        raise drift(command, field, "must be " + " or ".join(types))
    if ("pattern" in rule and re.fullmatch(rule["pattern"], value) is None
            or "minimum" in rule and value < rule["minimum"]):
        raise drift(command, field, "has an invalid value")


def validate(value, rule, command, field, warnings, *, optional=False):
    try:
        if optional and value in (None, "", [], {}):
            raise drift(command, field, "is null or empty")
        check_value(value, rule, command, field)
    except Failure as error:
        if not optional:
            raise
        warnings.append(str(error))
        return False
    if isinstance(value, dict):
        required = rule.get("required", ())
        for key, child in rule.get("properties", {}).items():
            path = f"{field}.{key}"
            if key not in value:
                error = drift(command, path, "is missing")
                if key in required:
                    raise error
                warnings.append(str(error))
            elif not validate(value[key], child, command, path, warnings, optional=key not in required):
                del value[key]
    if isinstance(value, list) and "items" in rule:
        value[:] = [item for index, item in enumerate(value)
                    if validate(item, rule["items"], command, f"{field}[{index}]", warnings, optional=optional)]
    return True
