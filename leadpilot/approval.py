"""Operator-only CLI. No approval action is exposed to the AI dispatcher."""

import json

from examples.scenarios import DEMO_TURNS
from leadpilot.conversation import Conversation
from leadpilot.leads import validate_draft
from leadpilot.storage.crm import CRM


def operator_review(crm, session):
    review = crm.begin_review(session)
    print(json.dumps(review.draft, ensure_ascii=False, indent=2))
    try:
        action = input("Оператор: APPROVE — сохранить, REJECT — отклонить. ").strip()
    except (EOFError, KeyboardInterrupt):
        action = "REJECT"
    return apply_operator_action(crm, review, action)


def apply_operator_action(crm, review, action):
    """Only call with input from the operator stage."""
    if action == "CANCEL":
        return crm.cancel(review)
    if action != "APPROVE":
        return crm.reject(review)
    decision = crm.approve(review)
    return crm.insert(review) if decision == "approved" else decision


def demo_session():
    """Replay the RU demo with an additional, explicitly synthetic contact."""
    session = Conversation(mode="offline")
    for text, _ in DEMO_TURNS["ru"]:
        session.send(text)
    session.draft = validate_draft(session.request_id,
                                   {**session.draft, "contact": "demo@example.com"})
    return session


def main():
    print("Офлайн-демо. Ответы модели и контакт синтетические. Запись в локальную SQLite реальная.")
    session = demo_session()
    with CRM() as crm:
        result = operator_review(crm, session)
    print(result)
    if result == "potential_duplicate":
        print("Проверьте совпадение контакта и услуги. Новая запись не создана.")


if __name__ == "__main__":
    main()
