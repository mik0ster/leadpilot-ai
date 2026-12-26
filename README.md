# LeadPilot AI

[![Offline tests](https://github.com/mik0ster/leadpilot-ai/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/mik0ster/leadpilot-ai/actions/workflows/tests.yml)

LeadPilot AI is a bilingual AI-powered lead qualification assistant designed to automate customer intake, identify business needs, recommend relevant services, and prepare structured CRM records for human approval. The project combines LLM integration, controlled tool execution, deterministic validation, and SQLite persistence. Designed for demonstration with synthetic data.

**Portfolio MVP** · Russian and English CLI · 139/139 offline tests passed · Live LLM integration previously validated in both languages

## Business problem

An incomplete sales handoff forces an operator to ask the same questions again. A wrong spending limit or duplicate record can also distort qualification. LeadPilot keeps the customer’s answers in a reviewable draft and leaves the decision to save it with the operator.

## Solution and key features

- Bilingual customer conversations in Russian and English.
- Structured extraction of business requirements, request volume, communication channels, and budget.
- Intelligent service matching against a predefined catalog.
- Application-level tool calling with controlled execution.
- Deterministic validation of model-generated data.
- Human-in-the-loop approval before CRM insertion.
- SQLite persistence and potential duplicate detection.
- Offline demonstration and optional live LLM integration through OpenRouter.

## Technology stack

Python 3.14.6 on Windows, `requests` 2.34.2, `python-dotenv` 1.2.4, OpenRouter, SQLite, JSONL and `unittest`.

## Quick start · Windows PowerShell

Verified on Windows with Python 3.14.6. Open PowerShell in the repository root alongside `workflow.py` and the `leadpilot/` package. The PyCharm terminal also works. If a Python environment is already active, skip the first two commands. The only direct third-party dependencies are requests and python-dotenv. SQLite ships with Python.

```powershell
python -m venv .venv
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m pip install -r requirements.txt
```

The second command puts the new interpreter first for this terminal session. Repeat it when opening a fresh terminal if your IDE has not already selected the environment.

## Offline portfolio demo

```powershell
python workflow.py offline ru
python workflow.py offline en
python workflow.py list ru
python workflow.py list en
```

The two scripted customer turns and model responses are simulated. The Python tools, validation, operator prompt and SQLite writes actually run. No API key or network is needed.

1. Watch the customer describe an online store with 500 daily requests and a spending ceiling of 300,000 RUB. LeadPilot asks about channels and receives Telegram and email.
2. At the local contact prompt, enter `demo-ru@example.com` for Russian or `demo-en@example.com` for English. Enter `/skip` to leave the contact missing and block insertion. No contact is generated.
3. Review the ID, fields, missing values, selected service and validation outcome. Only the exact operator action `APPROVE` authorizes insertion. `REJECT` declines the draft. `CANCEL` stops the workflow. Invalid decisions cancel safely.
4. Run the listing command in another process to verify persistence. Repeat a contact with the same service to see `potential_duplicate`. No record is merged or added.

To keep a demonstration separate from the default database, use the same directory for both commands.

```powershell
python workflow.py offline ru --data-dir output/rehearsal
python workflow.py list ru --data-dir output/rehearsal
```

### Example input and actual output

The English offline script supplies both customer messages. The CLI generates the question locally.

```text
Customer: We run an online store with 500 requests per day. We want to automate support, budget up to 300 000 RUB.
LeadPilot: Which channels do customers use to contact you?
Customer: Telegram and email.
```

With a fresh database, a synthetic local contact and `APPROVE`, the terminal includes these lines.

```text
CRM: saved
AI tools: SIMULATED
```

The saved record contains `support`, 500 daily requests, Telegram and email, and a maximum budget of 300,000 RUB. The model proposals are scripted. The Python dispatcher and SQLite operations run locally.

## Optional live LLM integration

Live mode sends customer messages and conversation context to OpenRouter. Use this mode only with separate approval for the request budget. Never enter real customer data or credentials in the dialogue.

Create a local template copy only if the file is absent.

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

Set `OPENROUTER_API_KEY` privately in `.env`. Leave `OPENROUTER_MODEL` at `openrouter/free` or specify a provider/model identifier ending in `:free`. Keep the actual key out of Git.

```powershell
python workflow.py live ru --max-requests 2
python workflow.py live en --max-requests 2
```

Each command starts its own session. The default limit is three HTTP attempts. The commands above cap each session at two. Failed requests count. There are no automatic retries, redirects, paid fallbacks or switches to simulated responses. Errors or an exhausted budget before qualification stop the workflow. An API request is never needed for local contact entry, review, listing or saving.

Type any synthetic message in the selected language. Answer one question at a time. Use `/skip` for an unknown optional answer or `CANCEL` to stop. If you include a contact in a live message it goes to the provider. A missing contact is collected locally after qualification. Try these two-turn acceptance scripts in separate sessions.

| Language | First message | Second message |
|---|---|---|
| RU | У нас интернет-магазин, 500 обращений в день. Хотим автоматизировать поддержку, бюджет до 300 000 ₽. | Telegram и почта. |
| EN | We run an online store with 500 requests per day. We want to automate support, budget up to 300 000 RUB. | Telegram and email. |

## Architecture

```mermaid
flowchart TD
    A[workflow.py] --> B[leadpilot/cli.py]
    B -->|Offline| C[examples/scenarios.py]
    B -->|Live| D[llm/client.py - OpenRouter]
    C --> E[llm/extraction.py - facts and tool proposals]
    D --> E
    E --> F[Validate draft and check sources]
    F --> G[conversation.py - merge updates]
    G --> H[tools/dispatcher.py - verify and run allowed calls]
    H --> I[storage/tool_log.py]
    H --> J{More questions?}
    J -->|Yes| B
    J -->|No| K[Check service and collect missing contact locally]
    K -->|Eligible| L{Operator approves snapshot?}
    L -->|No| M[Stop without saving]
    L -->|Yes| N[approval.py - authorize one insert]
    N --> O[storage/crm.py - check revision and duplicates]
    O -->|Eligible| P[Save in SQLite]
```

### Project structure

```text
leadpilot-ai/
├── workflow.py                   # Main entry point
├── leadpilot/
│   ├── cli.py                    # Dialogue, operator stage and CRM listing
│   ├── config.py                 # Resource paths and runtime defaults
│   ├── conversation.py           # History, corrections and revisions
│   ├── leads.py                  # Draft schema and qualification
│   ├── approval.py               # Operator decisions
│   ├── llm/
│   │   ├── client.py             # HTTP, free models and request budget
│   │   ├── extraction.py         # Response parsing and offline replay
│   │   └── system_prompt.txt
│   ├── validation/
│   │   ├── contacts.py
│   │   ├── grounding.py          # Source text and channel aliases
│   │   └── quantities.py         # Numbers, currencies and multipliers
│   ├── tools/
│   │   ├── dispatcher.py         # Allowlist, arguments and provenance
│   │   ├── handlers.py           # Service lookup, details and draft
│   │   ├── catalog.py
│   │   └── services.json
│   └── storage/
│       ├── crm.py                # SQLite records and decision audit
│       └── tool_log.py           # Sanitized JSONL events
├── examples/scenarios.py         # Synthetic RU and EN turns
├── tests/                        # Offline tests and shared helpers
├── .github/workflows/tests.yml
├── agent.py                      # Standalone extraction launcher
├── conversation.py               # Offline conversation launcher
├── approval.py                   # Operator demo launcher
├── .env.example
├── .gitignore
├── requirements.txt
├── BUILD_LOG.md
└── README.md
```

- [The CLI](leadpilot/cli.py) separates the customer stage, local contact collection, operator review and CRM listing.
- [Extraction](leadpilot/llm/extraction.py) uses the [system prompt](leadpilot/llm/system_prompt.txt) in live mode and [synthetic scenarios](examples/scenarios.py) offline. Duplicate JSON keys are rejected. Only validated business fields from the response enter the draft. Python controls the request ID, status and service selection.
- [Conversation state](leadpilot/conversation.py) tracks history, declined fields, corrections and revisions. `leads.py` validates the 13-field draft. `contacts.py` checks contact syntax and source context. `quantities.py` separates monetary amounts from daily counts.
- [The dispatcher](leadpilot/tools/dispatcher.py) implements **application-level tool calling**. Python validates up to three proposals per turn. Only `find_service`, `get_service_details` and `draft_lead` are available. The model cannot approve or save. This workflow does not use native API function calling.
- `catalog.py` checks the five synthetic services in [services.json](leadpilot/tools/services.json). If no lookup was proposed, the CLI explicitly runs a local catalog check. Ambiguous or unsupported needs block insertion. A maximum budget is a customer constraint, never a quote.
- [Operator review](leadpilot/approval.py) and [CRM insertion](leadpilot/storage/crm.py) require a ready conversation, ID, need, valid contact and catalog service. Approval binds to one snapshot and revision. Edits invalidate approval. Parameterized queries and a transaction protect insertion. A repeated ID is blocked by the primary key and a normalized contact/service match requires separate human investigation.
- By default `output/demo.sqlite3` stores leads and sanitized decision events in `audit_events`. `output/tools.jsonl` records tool activity without the customer payload. These runtime artifacts are ignored by Git. Listings omit contact details.

### Application-level tool calling

The model returns ordinary JSON in its message. For example, it can propose this request inside the response object.

```json
{"tool_requests": [{"name": "find_service", "arguments": {}}]}
```

The dispatcher checks the tool name, argument schema and current draft before calling a local Python function. Python supplies the customer data. Tool results update the session locally. The provider does not enforce this schema or execute the functions. Free models can omit proposals, repeat a lookup or return invalid JSON. A successful CRM write alone cannot establish that the model proposed the required tools.

### Strict acceptance

Use fresh directories and synthetic contacts. These commands contact OpenRouter and require separate authorization.

```powershell
python workflow.py live ru --max-requests 2 --strict-tools --data-dir output/acceptance-ru
python workflow.py live en --max-requests 2 --strict-tools --data-dir output/acceptance-en
```

Check both **CRM: saved** and **AI tools: PASS**. A pass requires successful model proposals for `find_service`, `get_service_details` and `draft_lead` across committed turns for the selected service. The JSONL result records origin (`model_proposal` or `application_fallback`), simulated, proposed, validated and executed flags. Offline fixtures and Python fallback never count toward AI success. This is application-level tool calling. If an approved lead is saved but the tools check fails, strict mode reports `tool_acceptance_failed` and exits with code 1. The saved row remains. Rejection or cancellation is never an accepted run.

Use complete emails, Telegram handles or phone numbers with 10–15 digits. In customer messages, include a phone label or a standalone international number. Unclear contacts require local entry. These checks do not verify ownership. State daily units separately from a maximum budget and currency. English accepts 300,000 RUB and both languages accept 300 000 RUB. Conflicts can require another turn. Channels accumulate unless explicitly replaced. A detected service refusal blocks automatic selection for the session and requires manual review.

### Numeric multipliers

Python checks the model's proposed number against the whole scaled amount. For example, a budget of 300 тыс. руб. means 300,000 RUB and 1.5 million USD means 1,500,000 USD. Use a space between the number and the multiplier. Supported scales include thousand and million, their common Russian forms and the abbreviations тыс. and млн. Daily counts require daily context. A conflicting proposal triggers clarification instead of automatic rescaling. For ambiguous ranges, compound expressions or unsupported units, give a single amount in digits with its currency.

## Testing

The [GitHub Actions workflow](.github/workflows/tests.yml) runs offline tests with Python 3.14 only when triggered manually. Dependency installation requires package access. The test step copies the launchers, package, prompts, examples and tests with their relative paths into a temporary directory, blocks Python socket calls and needs no API key. The results below are from local runs.

```powershell
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
```

**139/139 tests passed** on Python 3.14.6. Tests use synthetic inputs, mocked HTTP and temporary databases. Coverage includes untrusted approval attempts, malformed responses, field corrections, request limits, tool provenance, draft integrity, duplicates and SQLite reopening.

The final multiplier change was verified offline. Regression tests checked that an unscaled proposal of 300 for a budget of 300 thousand triggers clarification and that 300,000 survives approval and SQLite reopening. No live retest followed that change.

### Live acceptance history

The following runs used real OpenRouter responses through `openrouter/free`, two HTTP 200 responses per run and real Python tools. Customer messages and local contact data were synthetic. The test driver supplied an explicit simulated operator `APPROVE` only when review was reached. Each successful run persisted one lead in an isolated SQLite database and verified it after reopening.

| Run | Provider models in turn order | Strict tools | CRM | Time |
|---|---|---|---|---|
| Task 08 RU | `nvidia/nemotron-3.5-super-vl:free`, `liquid/lfm-3-1.7b:free` | Failed after one lookup | Review never reached | 46.78 s |
| Task 08 EN | `nvidia/nemotron-3.5-super-vl:free` twice | Passed | Saved and retrieved | 71.18 s |
| Task 08.2 RU retest | `nvidia/nemotron-3.5-super-vl:free`, `particle-ai/particle-1:free` | Passed | Saved and retrieved | 45.69 s |

The first Russian run stopped on turn two with `unsupported_text`. The response was not retained, so the exact rejected field remains unknown. Offline reproduction led to narrow channel alias handling, checks for repeated accepted fields and safer diagnostics. Only Russian was retested live after those changes. Both successful runs preserved 500 daily requests, 300,000 RUB, Telegram and email, and selected `support`. Every counted tool execution came from a model proposal.

## Security and privacy

Use synthetic contacts only. Messages and conversation history leave the machine in live mode. The local contact prompt runs after qualification. Keep `.env`, the database and runtime logs private. Customer text and model output cannot authorize a write. Neither the model nor the tool dispatcher has a CRM save action.

## Known limitations

The catalog and correction rules use phrase matching and can miss paraphrases. A session is held in memory. The CLI separates stages on one terminal without authenticating the operator. SQLite is local, unencrypted demonstration storage with no external CRM synchronization. The demo flags possible duplicates but provides no merge or override interface.

## AI-assisted development and personal contribution

[Mikail](https://github.com/mik0ster) is a banking analyst transitioning into Applied AI Engineering. He defined the qualification rules, operator approval boundary, bilingual scenarios and request limits. He used independent review findings to set regression and acceptance criteria. Codex assisted with implementation, automated tests, iterative validation and failure investigation. See the [development log](BUILD_LOG.md).

## Future improvements

- Evaluate qualification and tool selection on a broader set of synthetic multilingual conversations.
- Add an operator workflow for investigating possible duplicates without merging records automatically.
