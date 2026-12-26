"""LeadPilot CLI. Synthetic data only. No CRM operations during model turns."""

import argparse
import re
import sqlite3
from pathlib import Path

from examples.scenarios import DEMO_TURNS
from leadpilot.approval import apply_operator_action
from leadpilot.config import DEFAULT_DB
from leadpilot.conversation import Conversation, DECLINE
from leadpilot.leads import validate_draft
from leadpilot.llm import ExtractionError
from leadpilot.storage.crm import CRM
from leadpilot.tools import ToolError
from leadpilot.tools.catalog import load_catalog
from leadpilot.tools.dispatcher import dispatch
from leadpilot.validation.contacts import normalize_contact


RESULTS = {
    "negated": ("Обнаружен отказ от услуги. Нужна ручная проверка.", "Service declined. Manual review required."),
    "tool_acceptance_failed": ("Проверка вызовов модели не пройдена.", "Model tool acceptance failed."),
    "saved": ("Заявка сохранена в SQLite.", "Lead saved in SQLite."),
    "rejected": ("Оператор отклонил заявку.", "Operator rejected the lead."),
    "cancelled": ("Отменено. Заявка не сохранена.", "Cancelled. No lead saved."),
    "duplicate": ("Этот ID уже сохранён.", "This request ID already exists."),
    "potential_duplicate": ("Контакт и услуга уже есть в CRM. Проверьте совпадение. Запись не добавлена.",
                            "Contact and service already exist. Review the match. No new record."),
    "changed": ("Данные изменились. Нужна новая проверка.", "Draft changed. Review again."),
    "ineligible": ("Недостаточно данных для записи.", "Incomplete or invalid lead. No record saved."),
    "no_match": ("В каталоге нет подходящей услуги.", "No matching catalog service."),
    "ambiguous": ("Подходят несколько услуг. Нужен ручной выбор.", "Multiple matches. Manual selection required."),
    "request_limit": ("Лимит запросов исчерпан.", "Request limit reached."),
    "not_ready": ("Не указана потребность клиента.", "Business need is missing."),
    "timeout": ("OpenRouter не ответил вовремя.", "OpenRouter timed out."),
    "network_error": ("Ошибка соединения с OpenRouter.", "Unable to reach OpenRouter."),
    "rate_limited": ("OpenRouter ограничил частоту запросов.", "OpenRouter rate limit reached."),
    "missing_api_key": ("Ключ OpenRouter не настроен.", "OpenRouter key is missing."),
    "free_model_required": ("Выберите бесплатную модель.", "Select a free model."),
    "invalid_json": ("Модель вернула некорректный JSON.", "Model returned invalid JSON."),
    "invalid_response": ("Не удалось разобрать ответ модели.", "Unexpected model response."),
    "local_error": ("Проверьте локальные файлы и доступ к SQLite.", "Check local files and SQLite access."),
}


def _unsafe(text):
    return not text.replace("\u00a0", " ").isprintable() or re.search(
        r"sk-or-|sk-proj-|bearer\s+|openrouter_api_key|(?:api[_ -]?key|password)\s*[:=]", text, re.I)


def _read(prompt):
    while True:
        value = input(prompt).strip()
        if value and not _unsafe(value):
            return value
        print("Некорректный ввод / Invalid input")


def _show(draft, lang, valid):
    ru = lang == "ru"
    services = load_catalog()
    service = services.get(draft["service_id"])
    names = {
        "need": "Задача" if ru else "Need",
        "daily_request_volume": "Обращений в день" if ru else "Daily volume",
        "channels": "Каналы" if ru else "Channels",
        "max_budget": "Максимальный бюджет" if ru else "Maximum budget",
        "service_id": "Услуга" if ru else "Service",
        "contact": "Контакт" if ru else "Contact",
        "name": "Имя" if ru else "Name",
        "timeline": "Срок" if ru else "Timeline",
        "open_questions": "Открытые вопросы" if ru else "Open questions",
    }
    print(f"\n{draft['request_id']}  |  {draft['language']}  |  {draft['status']}")
    missing = []
    for key, label in names.items():
        value = draft[key]
        if value is None or value == []:
            missing.append(label)
            continue
        if key == "service_id" and service:
            value = f"{service['name'][lang]} ({value})"
        elif isinstance(value, list):
            value = ", ".join(value)
        elif key == "max_budget":
            value = format(value, ",").replace(",", " ") if ru else format(value, ",")
            value += " " + (draft["currency"] or ("(валюта не указана)" if ru else "(currency unknown)"))
        print(f"  {label}: {value}")
    if draft["max_budget"] is None and draft["currency"]:
        print("  Валюта:" if ru else "  Currency:", draft["currency"])
    print("  Не указано:" if ru else "  Missing:", ", ".join(missing) or "—")
    if valid:
        print("  Проверка пройдена. Нужен ответ оператора." if ru else
              "  Validation passed. Operator decision required.")
    else:
        print("  Запись заблокирована." if ru else "  Insertion blocked.")


def _dialogue(session, lang):
    ru = lang == "ru"
    offline = session.mode == "offline"
    samples = iter(DEMO_TURNS[lang])
    while True:
        if offline:
            turn = next(samples, None)
            if turn is None:
                return "ineligible"
            text = turn[0]
            print("Клиент:" if ru else "Customer:", text)
        else:
            text = _read("Клиент > " if ru else "Customer > ")
            if text.upper() in ("APPROVE", "REJECT"):
                print("Команда доступна только оператору." if ru else "Operator command only.")
                continue
        offset = len(session.tool_events)
        question = session.send(text)
        for event in session.tool_events[offset:]:
            print(f"  Python · {event['tool']} → {event['service_id'] or event['review_reason']}")
        if session.status == "cancelled":
            return "cancelled"
        if not question:
            return None
        print("LeadPilot:", question)
        if not offline and session.budget.used == session.budget.limit:
            return "request_limit"


def _contact(session, lang):
    """Direct contact entry stays local, including during a live session."""
    ru = lang == "ru"
    contact = session.draft["contact"]
    while True:
        try:
            normalize_contact(contact)
            break
        except ValueError:
            if contact:
                print("Проверьте формат контакта." if ru else "Invalid contact format.")
        contact = _read("Тестовый контакт (email, телефон или @имя) > " if ru else
                        "Synthetic contact (email, phone or @handle) > ")
        if contact.casefold() in ("cancel", "/cancel", "отмена", "отменить"):
            session.cancel()
            return "cancelled"
        if DECLINE.fullmatch(contact):
            return "ineligible"
    if contact != session.draft["contact"]:
        session.draft = validate_draft(session.request_id, {**session.draft, "contact": contact})
        session.revision += 1
    return None


def _qualify(session, lang):
    result = _dialogue(session, lang)
    if result:
        return result
    if not session.draft["need"]:
        return "not_ready"
    if session.service_review_reason == "not_checked":
        # A local rule may run the real catalog check if the model omitted it.
        print("Проверка каталога приложением" if lang == "ru" else "Application catalog check")
        match = dispatch({"name": "find_service", "arguments": {}},
                         draft=session.draft, log_path=session.log_path, trace=session.tool_trace,
                         origin="application_fallback", simulated=session.mode == "offline")
        session.service_review_reason = match["review_reason"]
        session.draft["service_id"] = match["service_id"]
        session.revision += 1
    if session.service_review_reason:
        return session.service_review_reason
    return _contact(session, lang)


def _operator(crm, session, lang):
    review = crm.begin_review(session)
    error = review.check()
    if error:
        _show(session.draft, lang, False)
        return error
    print("\n=== Проверка оператором ===" if lang == "ru" else "\n=== Operator review ===")
    _show(review.draft, lang, True)
    try:
        action = input("APPROVE / REJECT / CANCEL > ").strip()
    except (KeyboardInterrupt, EOFError):
        action = "CANCEL"
    if action not in ("APPROVE", "REJECT", "CANCEL"):
        print("Неизвестная команда." if lang == "ru" else "Unknown operator command.")
        action = "CANCEL"
    return apply_operator_action(crm, review, action)


def _run(args):
    lang = args.language
    ru = lang == "ru"
    db = args.data_dir / DEFAULT_DB.name
    if args.mode == "list":
        with CRM(db) as crm:
            rows = crm.list_leads()
        print("Заявок в SQLite:" if ru else "SQLite leads:", len(rows))
        services = load_catalog()
        for row in rows:
            name = services.get(row["service_id"], {}).get("name", {}).get(lang, "—")
            print(f"{row['request_id']} | {name} | {row['status']}")
        return "listed"

    session = Conversation(mode=args.mode, language=lang, max_requests=args.max_requests,
                           log_path=args.data_dir / "tools.jsonl")
    if args.mode == "offline":
        print("ОФЛАЙН • Ответы модели имитированы. Инструменты Python и SQLite работают локально."
              if ru else "OFFLINE • Simulated model responses. Real local Python tools and SQLite.")
    else:
        print("LIVE • OpenRouter. Только синтетические данные. Лимит запросов:" if ru else
              "LIVE • OpenRouter. Synthetic data only. Request limit:", args.max_requests)
    print("Для отмены введите CANCEL." if ru else "Enter CANCEL to stop.")
    try:
        result = _qualify(session, lang)
        if result:
            if result != "cancelled":
                _show(session.draft, lang, False)
            return result
        with CRM(db) as crm:
            result = _operator(crm, session, lang)
        print(f"CRM: {result}")
        if args.strict_tools and result == "saved" and not session.strict_tools_ok:
            return "tool_acceptance_failed"
        return result
    finally:
        verdict = "SIMULATED" if session.mode == "offline" else ("PASS" if session.strict_tools_ok else "FAIL")
        print("AI tools:", verdict)
        for event in session.tool_trace:
            print(f"  {event['origin']} · {event['tool']} · {event['status']}")
        print("Запросов к API:" if ru else "API requests:", session.budget.used)


def main(argv=None):
    parser = argparse.ArgumentParser(description="LeadPilot AI • SQLite demo")
    parser.add_argument("mode", choices=("offline", "live", "list"))
    parser.add_argument("language", choices=("ru", "en"))
    parser.add_argument("--max-requests", type=int, default=3)
    parser.add_argument("--strict-tools", action="store_true",
                        help="Require all three model-proposed tools for live acceptance")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DB.parent)
    args = parser.parse_args(argv)
    if args.strict_tools and args.mode != "live":
        parser.error("--strict-tools requires live mode")
    if args.max_requests < 1:
        parser.error("--max-requests must be positive")
    ru = args.language == "ru"
    try:
        result = _run(args)
    except (KeyboardInterrupt, EOFError):
        result = "cancelled"
    except (ExtractionError, ToolError) as error:
        result = str(error)
    except (OSError, sqlite3.Error, ValueError):
        result = "local_error"
    if result != "listed":
        labels = RESULTS.get(result, ("Операция прервана. Проверьте данные и настройки.",
                                      "Operation stopped. Check input and configuration."))
        print(f"{labels[0 if ru else 1]} [{result}]")
    return result
