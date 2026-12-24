"""Supported contact syntax and source checks for synthetic customer text."""

import re
import unicodedata


EMAIL = re.compile(
    r"[a-z0-9_%+-]+(?:\.[a-z0-9_%+-]+)*@"
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.ASCII)
HANDLE = re.compile(r"@[a-z][a-z0-9_]{3,30}[a-z0-9]", re.ASCII)
PHONE = re.compile(r"\+?(?:[1-9][0-9]{0,2}[ .-]?)?(?:\([0-9]{2,4}\)[ .-]?)?[0-9]+(?:[ .-][0-9]+)*")


def normalize_contact(contact):
    if not isinstance(contact, str):
        raise ValueError("invalid_contact")
    text = unicodedata.normalize("NFKC", contact).strip().lower()
    if EMAIL.fullmatch(text) and len(text) <= 254 and len(text.split("@")[0]) <= 64:
        return "email:" + text
    if HANDLE.fullmatch(text):
        return "handle:" + text
    digits = re.sub(r"\D", "", text)
    if (PHONE.fullmatch(text) and 10 <= len(digits) <= 15
            and (not text.startswith("+") or not digits.startswith("0"))):
        return "phone:" + digits
    raise ValueError("invalid_contact")


def supported_contact(value, source):
    """Keep only whole tokens. Numbers need positive telephone context."""
    try:
        kind = normalize_contact(value).split(":")[0]
    except ValueError:
        return False
    alternatives = re.findall(r"(?<![\w.+-])(?:[\w.+%-]+@[\w.-]+|@\w+|\+\d[\d ()-]{8,}\d)", source)
    if len({s.rstrip(".").casefold() for s in alternatives}) > 1:
        return False
    for match in re.finditer(re.escape(value), source, re.I):
        before, after = source[:match.start()].casefold(), source[match.end():].casefold()
        if re.search(r"[\w.@%+-]$", before) or re.match(r"[\w@%+-]|\.\w", after):
            continue
        nearby = re.split(r"[,;.!?\n]|\b(?:but|но|however|зато)\b", before)[-1]
        if re.search(r"\b(?:not|ignore|не|order|id|ticket|budget|номер заказа|заказ\w*|бюджет\w*|артикул)\b", nearby):
            continue
        if kind == "phone":
            if re.search(r"\d[ ()-]*$", before) or re.match(r"[ ()-]*\d", after):
                continue
            if re.match(r"\s*(?:₽|€|rub\b|usd\b|руб|заяв|requests)", after):
                continue
            cue = r"\b(?:phone|mobile|call|tel|contact|телефон\w*|тел|звон\w*|контакт\w*)\b"
            if not re.search(cue, nearby) and not (value.startswith("+") and not nearby.strip()):
                continue
        return True
    return False
