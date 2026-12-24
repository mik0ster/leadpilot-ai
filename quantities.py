"""Verify proposed numeric facts against explicit Russian or English units."""

import re
from decimal import Decimal


NUMBER = re.compile(r"(?<![\w+-])[0-9]+(?:[., \u00a0\u202f][0-9]+)*(?!\w)")
SCALE = re.compile(
    r"\s+(?:(?P<thousand>тыс\.?|тысяч(?:а|и)?|thousand)|"
    r"млн\.?|миллион(?:а|ов)?|million)(?!\w)"
)
DAILY = r"(?:daily|per day|a day|each day|в день|в сутки|за день|ежедневно)"
REQUESTS = r"(?:requests?|tickets?|leads?|messages?|inquiries|calls?|orders?|заяв\w*|обращени\w*|звонк\w*|сообщени\w*|заказ\w*)"
BUDGET = r"(?:budget|maximum spend|spending limit|бюджет\w*|лимит расходов)"
MONEY = re.compile(r"(?:\b(?:rub|руб\w*|rubles?|usd|dollars?|eur|euros?|евро|gbp|cny)\b|[₽€$£])")
ALIASES = {"RUB": r"руб\w*|rubles?|₽", "EUR": r"€|евро|euros?", "GBP": "£"}


def _decimal(token, language):
    token = " ".join(token.split())
    if re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?", token):
        return None if language == "ru" else Decimal(token.replace(",", ""))
    if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:[.,][0-9]{1,2})?", token):
        return Decimal(token.replace(" ", "").replace(",", "."))
    return None


def currency_present(text, code):
    pattern = rf"\b{re.escape(code.lower())}\b"
    if code in ALIASES:
        pattern += "|" + ALIASES[code]
    return bool(re.search(pattern, text.casefold()))


def _role(left, right, asked):
    """Only immediate units and the currently asked question bind a number."""
    prefix, suffix = left.strip(), right.strip().rstrip(".!?")
    if re.search(r"\b(?:id|order|заказ|номер|телефон|phone|reference)\s*[:#№-]?$", prefix):
        return None
    has_units = re.match(REQUESTS + r"\b", suffix)
    daily = (re.match(rf"(?:{REQUESTS}\s+)?{DAILY}\b", suffix)
             or re.search(rf"\b{DAILY}\s*[:=-]?$", prefix))
    money = MONEY.match(suffix) or re.search(MONEY.pattern + "$", prefix)
    budget = re.search(rf"\b{BUDGET}\b[^\d,;.!?]{{0,28}}$", prefix)
    if daily or has_units:
        return "daily_request_volume" if daily and not money and not budget else None
    if not prefix and not suffix:
        return asked
    if budget or (money and (asked == "max_budget" or
                              re.search(r"\b(?:до|up to|no more than|не более)\b", prefix))):
        return "max_budget"
    return None


def check_numbers(draft, source, asked, language, *, conversation=False):
    """Return fields needing clarification instead of guessing a conflicting value."""
    source = source.casefold()
    if not language:
        language = "ru" if re.search("[а-яё]", source) else "en"
    evidence = {"daily_request_volume": [], "max_budget": []}
    for match in NUMBER.finditer(source):
        left, right = source[:match.start()], source[match.end():]
        # Consume the multiplier (including an abbreviation period) before
        # checking the unit, so "тыс. руб." still binds to the same amount.
        scale = SCALE.match(right)
        if scale:
            right = right[scale.end():]
        role = _role(left, right, asked)
        if role in evidence:
            clause = re.split(r"[,;.!?\n]", left)[-1] + " " + re.split(r"[,;.!?\n]", right)[0]
            amount = _decimal(match.group(), language)
            if scale and amount is not None:
                amount *= 1000 if scale["thousand"] else 1000000
            # Unknown or stacked scales must never reduce to the leading number.
            suffix = right.lstrip()
            if (suffix and suffix[0] not in ",;.!?)" and not MONEY.match(suffix)
                    and not re.match(rf"(?:{REQUESTS}|{DAILY})\b", suffix)):
                amount = None
            evidence[role].append((amount, clause))

    invalid = set()
    for field, candidates in evidence.items():
        value = draft[field]
        if value is None:
            # A skipped explicit ceiling must not leave an old price in the draft.
            if conversation and field == "max_budget" and candidates:
                invalid.add(field)
            continue
        if len(candidates) != 1 or candidates[0][0] != Decimal(str(value)):
            invalid.add(field)
            continue
        _, clause = candidates[0]
        if field == "max_budget":
            if re.search(r"\b(?:maybe|perhaps|or|или|возможно|наверное)\b", clause):
                invalid.add(field)
            if draft["currency"] and not currency_present(clause, draft["currency"]):
                invalid.add("currency")
    if draft["currency"] and not currency_present(source, draft["currency"]):
        invalid.add("currency")
    return invalid
