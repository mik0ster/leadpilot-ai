"""Synthetic customer messages and simulated extraction results."""

SAMPLES = {
    "ru": ("Нужен чат-бот. В день 80 заявок. Бюджет до 50000 RUB.",
           dict(language="ru", need="Нужен чат-бот", daily_request_volume=80,
                max_budget=50000, currency="RUB")),
    "en": ("I'm Alex Demo. I need email support within two weeks. Contact demo@example.com.",
           dict(language="en", name="Alex Demo", need="email support", channels=["email"],
                timeline="within two weeks", contact="demo@example.com")),
}


DEMO_TURNS = {
    "ru": (
        ("У нас интернет-магазин, 500 обращений в день. Хотим автоматизировать поддержку, бюджет до 300 000 ₽.",
         dict(language="ru", need="Хотим автоматизировать поддержку",
              daily_request_volume=500, max_budget=300000, currency="RUB")),
        ("Telegram и почта.", dict(channels=["Telegram", "почта"])),
    ),
    "en": (
        ("We run an online store with 500 requests per day. We want to automate support, budget up to 300 000 RUB.",
         dict(language="en", need="We want to automate support",
              daily_request_volume=500, max_budget=300000, currency="RUB")),
        ("Telegram and email.", dict(channels=["Telegram", "email"])),
    ),
}
