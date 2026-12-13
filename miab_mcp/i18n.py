"""Message translation and HTTP language negotiation."""

import json
import re
from pathlib import Path


MESSAGES = json.loads(Path(__file__).with_name("messages.json").read_text(encoding="utf-8"))
DEFAULT_LOCALE = "en"
REGIONAL_FALLBACK = {"pt": "pt-PT", "no": "nb"}
CATALOG_LOCALES = {locale.lower(): locale for locale in MESSAGES}
LANGUAGE_PREFERENCE = re.compile(
    r"(?P<tag>[a-zA-Z]{1,8}(?:-[a-zA-Z0-9]{1,8})*)"
    r"(?:[ \t]*;[ \t]*q=(?P<weight>0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?))?",
    re.IGNORECASE | re.ASCII,
)


def select_locale(header: str) -> str:
    """Return the highest-ranked supported language, preserving header order for ties."""
    selected, best_weight = DEFAULT_LOCALE, 0.0
    for entry in header.split(","):
        preference = LANGUAGE_PREFERENCE.fullmatch(entry.strip())
        if preference is None:
            continue
        tag = preference["tag"].lower()
        language, _, _ = tag.partition("-")
        locale = CATALOG_LOCALES.get(tag, REGIONAL_FALLBACK.get(language, language))
        weight = float(preference["weight"] or "1")
        if locale in MESSAGES and weight > best_weight:
            selected, best_weight = locale, weight
    return selected


def translate(code: str, locale: str) -> str:
    fallback = MESSAGES[DEFAULT_LOCALE]
    return MESSAGES.get(locale, fallback).get(code, fallback[code])
