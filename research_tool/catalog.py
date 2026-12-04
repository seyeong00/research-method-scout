"""Built-in research fields and literature starting points."""

import json
from pathlib import Path
import re


FIELDS = json.loads(Path(__file__).with_name("fields.json").read_text(encoding="utf-8"))


def _key(value):
    return re.sub(r"[\W_]+", "", value.casefold())


_BY_ALIAS = {
    _key(alias): field
    for field_id, field in FIELDS.items()
    for alias in (field_id, field["name"], *field["aliases"])
}


def domain_name(value):
    """Map known aliases to a field, keeping other research domains intact."""
    field = _BY_ALIAS.get(_key(value))
    return field["name"] if field else value.strip()


def domain_names(values):
    return list(dict.fromkeys(domain_name(value) for value in values))


def field_guide(domains=None):
    """Search hints for the model or researcher, distinct from corpus evidence."""
    names = None if domains is None else set(domain_names(domains))
    return [{"name": field["name"], "venues": field["venues"], "example": field["example"]}
            for field in FIELDS.values() if names is None or field["name"] in names]
