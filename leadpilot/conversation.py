"""In-memory qualification with application-level catalog tools and no CRM."""

import argparse
import json
import re
from copy import deepcopy
from uuid import uuid4

from examples.scenarios import DEMO_TURNS
from leadpilot.leads import validate_draft
from leadpilot.llm import ExtractionError
from leadpilot.llm.client import RequestBudget
from leadpilot.llm.extraction import BUSINESS_FIELDS, extract_turn
from leadpilot.tools import ToolError
from leadpilot.tools.dispatcher import dispatch
from leadpilot.tools.handlers import service_negated
from leadpilot.validation.quantities import MONEY, currency_present

QUESTIONS = {
    "need": {"ru": "Какую задачу вы хотите решить?",
             "en": "What business problem would you like to solve?"},
    "daily_request_volume": {"ru": "Сколько обращений вы получаете в день?",
                             "en": "How many requests do you receive per day?"},
    "channels": {"ru": "По каким каналам к вам обращаются клиенты?",
                 "en": "Which channels do customers use to contact you?"},
    "max_budget": {"ru": "Какой максимальный бюджет вы готовы выделить?",
                   "en": "What is your maximum budget?"},
}
DECLINE = re.compile(
    r"^(?:/skip|skip|unknown|not sure|i (?:don['’]t|do not) know(?: yet)?|(?:i )?(?:prefer not to|rather not) "
    r"(?:say|share|answer|disclose)|пропустить|пропустим|(?:пока )?не знаю(?: пока)?|не определились|"
    r"не хочу (?:отвечать|говорить|указывать|раскрывать)|не скажу)[.!]?$", re.I)
FIELD_DECLINES = {
    "max_budget": r"budget|бюджет\w*",
    "daily_request_volume": r"volume|daily requests|объ[её]м\w*|количество обращений",
    "channels": r"channels?|канал\w*",
}


def _declined_fields(text):
    declined = set()
    for clause in re.split(r"[.!?;,\n]", text.casefold()):
        if re.search(r"неизвест\w*|не (?:знаю|определ[её]н|скажу|раскры\w*|хочу|готов\w*)|"
                     r"unknown|undecided|prefer not|rather not|don['’]t know|do not know", clause):
            declined.update(k for k, pattern in FIELD_DECLINES.items() if re.search(pattern, clause))
    return declined


CORRECTION = re.compile(
    r"\b(?:actually|correction|instead|change|update|replace|i meant|corrected|new|"
    r"поправка|на самом деле|точнее|вместо|нов\w+|исправ\w*|замен\w*|уточн\w*|ошиб\w*)\b", re.I)


def _standalone_refusal(text):
    if DECLINE.fullmatch(text):
        return True
    return re.fullmatch(
        r"(?:не хочу (?:раскрывать|указывать)|не знаю|не скажу|prefer not to (?:say|share)) "
        r"(?:the |my )?(?:бюджет|каналы|объ[её]м|budget|channels|volume)[.!]?", text, re.I)


def _replaces(text, field, value):
    # Bind an edit to the clause containing the extracted value, not the entire turn.
    for clause in re.split(r"[,;!?]|\.(?:\s|$)", text.casefold()):
        if value.casefold() not in clause:
            continue
        if field in ("channels", "open_questions"):
            return bool(re.search(r"\b(?:only|replace|instead|только|замен\w*|вместо)\b", clause))
        return bool(CORRECTION.search(clause) or re.match(r"^(?:correction|поправка|actually),", text, re.I))
    return False


class Conversation:
    def __init__(self, *, mode="offline", language=None, max_requests=5, log_path=None):
        if mode not in ("offline", "live"):
            raise ValueError("invalid_mode")
        self.mode = mode
        self.budget = RequestBudget(max_requests)
        self.log_path = log_path
        self.request_id = str(uuid4())
        self.revision = 0
        self.draft = validate_draft(self.request_id, {"language": language})
        self.history = []
        self.status = "collecting"
        self.declined = set()
        self.asked = None
        self._failed = None
        self._question_language = self.draft["language"]
        self.tool_events = []
        self.tool_trace = []
        self.service_details = None
        self.service_review_reason = "not_checked"

    def cancel(self):
        self.revision += 1
        self.status = "cancelled"
        self.asked = self._failed = None

    def retry(self):
        """Only an explicit call retries the last failed turn."""
        if self._failed is None:
            raise ValueError("nothing_to_retry")
        return self.send(self._failed)

    @property
    def strict_tools_ok(self):
        """Only committed, successful model proposals for the current service count."""
        completed = {event["tool"] for event in self.tool_events
                     if event["origin"] == "model_proposal" and not event["simulated"]
                     and event["validated"] and event["executed"] and event["status"] == "ok"
                     and event["service_id"] == self.draft["service_id"]}
        return (self.status == "ready_for_review" and not self.awaiting_retry
                and {"find_service", "get_service_details", "draft_lead"} <= completed)

    @property
    def awaiting_retry(self):
        return self._failed is not None

    def _context(self):
        return deepcopy({
            "history": self.history,
            "known": {k: self.draft[k] for k in BUSINESS_FIELDS if self.draft[k] is not None},
            "asked": self.asked,
        })

    def _merge(self, text, updates, clarify):
        if not isinstance(updates, dict):
            raise ExtractionError("invalid_response")
        updates = validate_draft(self.request_id, {k: updates.get(k) for k in BUSINESS_FIELDS})
        values = {k: self.draft[k] for k in BUSINESS_FIELDS}
        if "daily_request_volume" in clarify:
            values["daily_request_volume"] = None
        if "max_budget" in clarify:
            values["max_budget"] = values["currency"] = None
        elif updates["max_budget"] is not None:
            # A new ceiling must not silently inherit a different currency.
            if (values["currency"]
                    and not updates["currency"] and not currency_present(text, values["currency"])
                    and (MONEY.search(text.casefold()) or
                         values["max_budget"] not in (None, updates["max_budget"]))):
                values["max_budget"] = values["currency"] = None
                clarify.add("max_budget")
            else:
                values["max_budget"] = updates["max_budget"]
                values["currency"] = updates["currency"] or values["currency"]
        elif updates["currency"]:
            if values["max_budget"] is not None and values["currency"] not in (None, updates["currency"]):
                values["max_budget"] = None
                clarify.add("max_budget")
            values["currency"] = updates["currency"]
        for field in BUSINESS_FIELDS:
            value = updates.get(field)
            if field in ("currency", "max_budget") or value is None or value == []:
                continue
            if field == "language" and values[field]:
                continue
            if field in ("channels", "open_questions"):
                if values[field] and not any(_replaces(text, field, v) for v in value):
                    value = list(dict.fromkeys(values[field] + value))
                values[field] = value
            elif values[field] is None or field == "daily_request_volume" or _replaces(text, field, value):
                values[field] = value
        if values["need"] == self.draft["need"]:
            values["service_id"] = self.draft["service_id"]
        return validate_draft(self.request_id, values)

    def send(self, text):
        """Commit a complete turn only after successful extraction and validation."""
        if self.status == "cancelled":
            raise ValueError("conversation_cancelled")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty_message")
        text = text.strip()
        if text.casefold() in ("/cancel", "cancel", "отмена", "отменить"):
            self.history.append({"role": "user", "content": text})
            self.cancel()
            return None

        declined = self.declined | _declined_fields(text)
        first_clause = re.split(r"[,;.!?\n]|\b(?:but|но)\b", text.casefold(), maxsplit=1)[0]
        if self.asked in FIELD_DECLINES and DECLINE.fullmatch(first_clause.strip()):
            declined.add(self.asked)
        events = []
        details = self.service_details
        reason = self.service_review_reason
        if self.asked and (DECLINE.fullmatch(text) or
                           (self.asked in declined and _standalone_refusal(text))):
            declined.add(self.asked)
            candidate = self.draft
        else:
            try:
                clarify = set()
                updates, proposals = extract_turn(text, mode=self.mode, request_id=self.request_id,
                                                  context=self._context(), budget=self.budget,
                                                  clarify=clarify)
                candidate = self._merge(text, updates, clarify)
                declined.difference_update(clarify - _declined_fields(text))
                if candidate["need"] != self.draft["need"]:
                    details, reason = None, "not_checked"
                if service_negated(text) or self.service_review_reason == "negated":
                    candidate["service_id"] = None
                    details, reason = None, "negated"
                for proposal in proposals:
                    result = dispatch(proposal, draft=candidate, log_path=self.log_path,
                                      origin="model_proposal", trace=self.tool_trace,
                                      blocked=reason == "negated", simulated=self.mode == "offline")
                    candidate = result.get("draft", candidate)
                    candidate["service_id"] = result["service_id"]
                    reason = result["review_reason"]
                    if proposal["name"] == "get_service_details":
                        details = result if result["service_id"] else None
                    events.append(self.tool_trace[-1])
            except (ExtractionError, ValueError, ToolError):
                self._failed = text
                raise

        language = candidate["language"] or self._question_language
        if language is None:
            language = "ru" if re.search("[а-яё]", text, re.I) else "en"
        missing = [k for k in QUESTIONS if candidate[k] is None or candidate[k] == []]
        asked = next((k for k in missing if k not in declined), None)
        question = QUESTIONS[asked][language] if asked else None
        self.history.append({"role": "user", "content": text})
        if question:
            self.history.append({"role": "assistant", "content": question})
        self.draft = candidate
        self.revision += 1
        self.tool_events.extend(events)
        self.service_details = details
        self.service_review_reason = reason
        self._question_language = language
        self.declined = declined
        self.asked = asked
        self.status = "collecting" if asked or not candidate["need"] else "ready_for_review"
        self._failed = None
        return question


def main():
    parser = argparse.ArgumentParser(description="Offline simulated conversation")
    parser.add_argument("language", choices=("ru", "en"))
    args = parser.parse_args()
    session = Conversation(mode="offline")
    for text, _ in DEMO_TURNS[args.language]:
        session.send(text)
    print(json.dumps({"mode": "offline (simulated model, real Python tools)",
                      "history": session.history, "tools": session.tool_events,
                      "service_details": session.service_details,
                      "service_review_reason": session.service_review_reason,
                      "status": session.status, "draft": session.draft},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
