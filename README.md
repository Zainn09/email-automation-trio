# email-automation-trio

**A personal Agency OS for a one-person web/design agency** — client-acquisition
module first, built so automation *assists* a human instead of impersonating one.

The **trio** is the three engines:

| Engine | What it does |
|---|---|
| **Prospector** | Lead intake (CSV/manual), email validation, duplicate & suppression checks, lead quality scoring (0–100) |
| **Auditor** | Fetches each prospect's website, extracts *grounded evidence* (load time, meta tags, viewport, CTA, pixel, analytics) plus a **section-by-section homepage walkthrough** — named sections in visitor order, the site's own menu labels, CTA wording, contact options, social links, platform, image alt coverage, stale footer copyright — overlays **real Lighthouse scores via PageSpeed Insights** when reachable (`PAGESPEED_API_KEY` env — free, optional; keyless also works at low volume), scores 5 areas, generates a **personalized mini-audit report** — the reason your email deserves attention |
| **Outreach** | Turns evidence into drafts (template / OpenAI / prompt-handoff), runs a **human approval queue**, sends only through the **safety engine**, schedules follow-ups, and stops instantly on any reply |

Around them: an **SQLite lead database** (the system's memory), a
**safety engine** (its conscience), and a **Sales Engine** (quotation →
contract → invoice → payment → project, human approval at every step).

The sender side follows the plan's architecture: the Sales Engine says
`SEND MESSAGE #8291` and never touches Gmail — **Outbox / SMTP /
Playwright-Gmail are interchangeable `SenderBackend` implementations**,
and mailboxes are used only when explicitly enabled.

> Design principle: **quality > quantity**. 50 well-researched prospects beat
> 500 generic blasts — and won't burn your domain.

---

## Quickstart (zero dependencies — Python 3.11+ stdlib only)

```bash
python -m salesos.cli demo-seed     # realistic sample data (clearly labelled demo)
python -m salesos.cli serve         # → http://localhost:8000  (Agency Command Center)
```

Then a real workflow:

```bash
# 1. PROSPECT
python -m salesos.cli add-lead --email owner@theshop.com --contact-name "Jane" \
       --company "The Shop" --website theshop.com --source google-maps
python -m salesos.cli import leads.csv --source google-maps

# 2. AUDIT — evidence first, never let AI guess
python -m salesos.cli audit                      # all unaudited leads
python -m salesos.cli audit --lead 3             # one lead; report in data/reports/

# 3. OUTREACH — AI drafts, you approve, safety engine gates every send
python -m salesos.cli campaign create "Website Audit" --cap 15
python -m salesos.cli draft "Website Audit" --limit 5 --min-score 40
python -m salesos.cli queue                      # review drafts
python -m salesos.cli show 7                     # read one in full
python -m salesos.cli approve --all
python -m salesos.cli send --limit 5             # writes .eml files to data/outbox/

# 4. REPLIES & BOUNCES — the moment a human answers (or an address dies),
#    automation steps aside
python -m salesos.cli replies mark owner@theshop.com
python -m salesos.cli bounce mark dead@example.com --note "550 5.1.1 user unknown"

# 5. STATUS as the deal moves
python -m salesos.cli status owner@theshop.com call_booked

# 6. PANIC BUTTON
python -m salesos.cli pause-all                  # instantly blocks every send
python -m salesos.cli resume-all

python -m salesos.cli stats                      # terminal command center
```

## Before your first real campaign

Read **[docs/SETUP-DELIVERABILITY.md](docs/SETUP-DELIVERABILITY.md)** — domain
separation, SPF/DKIM/DMARC, the 4-week warmup schedule, bounce/complaint
tripwires, and list hygiene. Deliverability is the #1 way this kind of system
fails; the checklist is a prerequisite, not a suggestion.

A ready-to-fill prospect sheet lives at `examples/leads-template.csv`.

## Sales engine (Phase 4–4.7 of the implementation plan)

```bash
python -m salesos.cli services list                 # catalog (prices are data — edit freely)
# Quote with a structured scope instead of free text:
python -m salesos.cli quote new --lead jane@theshop.com --service "Shopify Development" \
    --pages 3 --sections 10 --integrations 1 --integration-names "Klaviyo" --urgent --add-ons 100
python -m salesos.cli quote preview --service "Shopify Development" \
    --answers '{"pages":3,"sections":10,"integrations":1,"urgent":true}' --add-ons 100
python -m salesos.cli quote submit 1
python -m salesos.cli quote approve 1 --price 900   # inside min/max guardrails or rejected
python -m salesos.cli quote sent 1 && python -m salesos.cli quote accept 1
python -m salesos.cli contract sign 1               # → deposit invoice auto-drafted
python -m salesos.cli invoice approve 1 && python -m salesos.cli invoice sent 1
python -m salesos.cli invoice paid 1 --method "bank transfer"   # → project auto-created
python -m salesos.cli deals                         # open pipeline overview
```

**Suggested Price = base × scope × complexity × urgency + add-ons**, clamped
to the service's min/max guardrails with the clamp flagged. Complexity
(LOW/MEDIUM/HIGH) is computed from structured scope answers with auditable
point reasons. Pricing lives in `services` + `pricing_rules` tables — change
numbers without changing code.

**The acceptance state machine** (single source of truth on the quotation):

```
QUOTATION_DRAFT → PENDING_APPROVAL → SENT → VIEWED → ACCEPTED →
CONTRACT_PENDING → CONTRACT_SIGNED → INVOICE_PENDING → INVOICE_SENT →
PAYMENT_PENDING → PAID → PROJECT_READY     (+ NEGOTIATION / DECLINED / EXPIRED / CANCELLED)
```

Acceptance auto-drafts the contract → signature auto-drafts the 50% deposit
invoice → payment marks the invoice PAID, auto-creates the project and
promotes the lead to CLIENT. A FINAL invoice for the remaining 50% is one
command away (`invoice final <quotation-id>`). Documents are printable
light HTML+Markdown in `data/docs/` (viewable from the dashboard).
**Contract/invoice templates are starting points — get legal review for
your jurisdictions; they are not legal advice.**

### Client onboarding (Phase 5)

The moment a project is created it gets a 5-step kickoff checklist and a
client packet (`data/docs/onboarding-PRJ-n.md` — questionnaire, access and
asset checklists, scope sign-off). **Work cannot be started — READY →
ACTIVE — until every required item is DONE or NA**; a human can force-start,
which is logged as `ONBOARDING_OVERRIDE`. Nothing auto-completes.

```bash
python -m salesos.cli project list                  # includes onboarding progress
python -m salesos.cli onboarding list 1             # the checklist
python -m salesos.cli onboarding done --note "call held"  2
python -m salesos.cli onboarding packet 1           # regenerate the client packet
python -m salesos.cli project start 1               # gated — refuses until complete
```

Items are tickable from the dashboard project cards too.

### Retention — care plans (Phase 6)

A finished project logs a `CARE_PLAN_SUGGESTED` event; a **human** decides
whether to offer one. Tiers live in `settings.care_plan_tiers` (Care Light
$150 / Pro $400 / Full $800 monthly — edit freely, prices are data). The
offer renders a printable doc; activation is manual; every ACTIVE plan gets
a **monthly review cadence** — due reviews surface as a Command Center card,
and MRR (sum of ACTIVE plans) is a stat card.

```bash
python -m salesos.cli careplan offer 1 --tier pro            # DRAFT + doc
python -m salesos.cli careplan activate 1                    # human decision
python -m salesos.cli careplan review 1 --note "check-in ok" # rolls 30 days
python -m salesos.cli careplan due                           # reviews overdue
```

## Sender backends & mailboxes (Phase 7 architecture)

```bash
python -m salesos.cli mailbox add sales@myagency.com --backend playwright_draft --cap 15
python -m salesos.cli mailbox login sales@myagency.com   # one-time visible login; profile persists
python -m salesos.cli mailbox list
```

### Real-world validation — the gate Sprint 8 hangs on

Before any controlled automation, the sender stack must be validated by a
**human** against **real** Gmail: visible login → dry-run draft you can see
in Drafts → one real send that arrives. Each step records evidence, and
`sender_validated` only flips when all three are done plus explicit arrival
confirmation — nothing else can set it.

```bash
python -m salesos.cli mailbox validate login you@gmail.com
python -m salesos.cli mailbox validate draft you@gmail.com --to you@gmail.com
python -m salesos.cli mailbox validate send  you@gmail.com --to you@gmail.com
python -m salesos.cli mailbox validate done  you@gmail.com --confirm-arrived
python -m salesos.cli mailbox validate status
```

Full checklist and prerequisites: **[docs/REAL-WORLD-VALIDATION.md](docs/REAL-WORLD-VALIDATION.md)**.
Offline, the real backend can be exercised without touching Google:

```bash
python scripts/validate_browser.py   # 20 checks — real Chromium vs local mock Gmail
```

`outbox` (default) writes `.eml` files — you press send. `smtp` uses env vars.
`playwright_draft` composes in Gmail via a persistent per-mailbox Chrome
profile and **can only save drafts**; `playwright_send` sends (Ctrl+Enter)
from the approved, safety-gated queue only. A mailbox is used solely when
`enabled=1 AND status=ACTIVE` — the system never picks one implicitly.
Requires `pip install playwright && playwright install chromium`; everything
degrades gracefully without it.

### Retries — failures don't die, they back off

A failed send (mailbox error, backend hiccup) automatically enqueues a retry
job: **15 min → 1 h → 4 h** between attempts, max **3** attempts
(`settings.max_retry_attempts`). Every attempt re-checks the *entire* safety
gate first:

- transient block (global pause, caps) → **rescheduled**, attempt not burned
- permanent block (suppression, reply, DO_NOT_CONTACT) → job **DEAD** immediately
- success → same `_mark_sent()` path as a live send (FAILED → SENT)
- attempts exhausted → message stays **FAILED** + `RETRY_EXHAUSTED` event

One live job per message (deduped enqueue); and a FAILED message blocks
duplicate drafting — retry it or cancel it, never clone it.

```bash
python -m salesos.cli retry list        # the queue with attempts/errors
python -m salesos.cli retry process     # sweep due jobs (cron-friendly)
```

The Command Center stats show retries due/pending/dead.

## Controlled automation (Sprint 8) — the gated autopilot

The plan gates this sprint on **real-world validation of the sender stack**
(a human completing [docs/REAL-WORLD-VALIDATION.md](docs/REAL-WORLD-VALIDATION.md)
on the machine that owns the mailbox). The engine honours that in code:

* **Gate 1 — `sender_validated`**: only `mailbox validate done
  --confirm-arrived` (after visible login, dry-run draft, one real send that
  **arrived**) can set it. No code path else does.
* **Gate 2 — `automation_enabled`**: an explicit human `automation enable`,
  which itself refuses while Gate 1 is closed.
* **Kill switch**: `pause-all` blocks every tick instantly (and the safety
  gate re-checks it per message anyway).
* **Humans approve everything**: the autopilot only ever *drafts* due
  follow-ups (DRAFT status) and *sends from the APPROVED queue*. It never
  approves anything.
* **Its own daily cap** (`automation_daily_cap`, default 10 — tighter than
  the global cap), counted from the audit log, plus
  `automation_send_spacing_seconds` (default 60) between sends.
* **Circuit breaker**: a lost Gmail session (`not logged in`) or an
  all-failure run disarms the autopilot immediately and logs why — a human
  must investigate and re-enable. Failed sends go to the retry engine as
  usual.

```bash
python -m salesos.cli automation status    # gates, caps, remaining today
python -m salesos.cli automation enable    # refuses until sender_validated
python -m salesos.cli automation tick      # one controlled pass (cron-friendly)
python -m salesos.cli automation watch --interval 300 --max-hours 8
python -m salesos.cli automation disable   # the off switch (also auto on faults)
```

Everything is in the `events` audit log (`AUTOMATION_*`, `MESSAGE_SENT`
with `actor=automation`). If you use cron, pair ticks with
`retry process` — both are idempotent, both re-check all gates.

## The pipeline (what the design discussion specified)

```
                 PROSPECT ──(add-lead / import CSV)
                    ↓
             DATA VALIDATION ── syntax, disposable domains
                    ↓
             DUPLICATE CHECK ── DB unique + per-campaign partial-unique index
                    ↓
             SUPPRESSION CHECK ── global, forever
                    ↓
             QUALITY SCORE ── 0–100, weighted (contact/site/opportunity/size/fit)
                    ↓
             AUDIT ── fetch site → evidence → scores → 1-page report
                    ↓
             AI/TEMPLATE DRAFT ── grounded ONLY in evidence
                    ↓
             HUMAN APPROVAL ←── you read, edit, approve (nothing bypasses this)
                    ↓
             SAFETY GATE ── caps, pauses, suppression, mailbox status
                    ↓
                 SEND (outbox .eml → you press send in your mail app)
                    ↓
              REPLY CHECK
             ↙           ↘
         NO REPLY        REPLY → mark → all pending automation CANCELLED
            ↓                          ↓
      FOLLOW_UP (max 2,              HUMAN → call_booked → client →
      3-day delay)                   contract → invoice → project …
```

## Safety controls (non-negotiable, all implemented)

1. **Global PAUSE ALL** — header button / `pause-all`; the send gate hard-rejects everything
2. **Per-campaign pause/stop** — dashboard Campaigns tab
3. **Per-mailbox pause + daily cap**
4. **Per-contact STOP** — `stop-contact` → global suppression list, forever; and company-wide `stop-domain` ("don't contact our company again") blocks every person at that domain, past and future
5. **Daily send caps** — global *and* per-campaign, checked at send time
6. **Duplicate prevention** — DB-level partial unique index: one live message of each kind per lead per campaign, plus can-draft/can-send checks
7. **Reply detection** — `replies mark` (manual) or `replies scan` (IMAP): flips lead to `REPLIED` and **auto-cancels all pending drafts**
8. **Bounce handling** — `bounce mark` sends hard bounces to the same permanent suppression list (a dead address mailed twice is reputation damage); the Command Center tracks a Bounced count as a tripwire
9. **Opt-out honoured everywhere** — intake refuses suppressed addresses; drafts and sends refuse them too
10. **Status machine** — automation never touches `REPLIED/CALL_BOOKED/NEGOTIATING/CLIENT/COMPLETED/DO_NOT_CONTACT`
11. **Full audit log** — every action in the `events` table + dashboard Activity feed
12. **Human approval for everything important** — sends happen only from the APPROVED queue
13. **Grounded copy** — the copy engine receives structured audit evidence only; it cannot hallucinate a redesign that never happened

## Copy modes (`copy_mode` setting)

- `template` (default) — deterministic, offline, evidence-grounded. Always works.
- `openai` — set `OPENAI_API_KEY` (+ optional `OPENAI_BASE_URL`, `OPENAI_MODEL`). Falls back to template on any error.
- `handoff` — writes a paste-ready prompt to `data/prompts/lead-N-prompt.txt` for your **Playwright → ChatGPT/Gemini** flow; the draft keeps a template body so the queue never blocks.

## Sender backends (`sender_mode` setting)

- `outbox` (default, Phase 1) — writes ready-to-send `.eml` files to `data/outbox/`. You open, sanity-check, press send. Zero runaway risk.
- `smtp` — `SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS` env vars (e.g. Gmail + app password).
- `playwright` — explicit placeholder. Browser-driven Gmail sending is **Phase 7**; raising an error instead of silently pretending is intentional.

## Reply scanning (optional)

```bash
export IMAP_HOST=imap.gmail.com IMAP_USER=you@gmail.com IMAP_PASS=app-password
python -m salesos.cli replies scan     # auto-stops sequences for anyone who wrote back
```

## The opportunity generator

Each audited lead gets one recommended service, so the pitch is *"we noticed X, we fix X"*:

slow load/mobile → **PERFORMANCE** · on-page gaps → **SEO** · strong site, no pixel → **META_ADS** · strong site + traffic → **CRO** · dated UX → **WEB_REDESIGN** · no site → **NEW_WEBSITE**

## Data layout

```
data/                 (git-ignored)
  salesos.db          SQLite — leads, campaigns, audits, messages, suppression, events
  reports/            1-page mini-audit reports (.md + styled .html)
  outbox/             ready-to-send .eml drafts
  prompts/            paste-ready AI prompts (handoff mode)
```

## Testing

```bash
python scripts/selftest.py    # 128 end-to-end checks against a scratch DB
```

## Compliance note

Cold outreach rules vary by jurisdiction (CAN-SPAM, GDPR/PECR, CASL, …).
This tool bakes in the mechanics (identity, honest subject lines, one-time
relevance basis, instant opt-out, permanent suppression) but **you** are
responsible for the rules that apply to you and your recipients. Keep volume
modest, lists clean, and get proper legal advice before scaling.

## Roadmap — reconciliation against the implementation plan

| Sprint (plan) | Status |
|---|---|
| 1. Pricing engine (catalog, scope, complexity, rules, guardrails) | ✅ done |
| 2. Quotation engine (template, numbers, documents, approval) | ✅ done |
| 3. Contract + invoice + payment tracking | ✅ done |
| 4. Sender architecture (`SenderBackend` interface) | ✅ done |
| 5. Playwright Gmail — **draft mode** | ✅ done |
| 6. Playwright human-approved sending | ✅ structure in place — test with a real mailbox (`mailbox login`) |
| 7. Sender safety hardening (screenshots, retries, failure logs) | ✅ done |
| 8. Controlled automation | ✅ built, double-gated — unlocks after [real-world validation](docs/REAL-WORLD-VALIDATION.md) |
| 5 (client phases). Client onboarding checklist + project gate | ✅ done |
| 6 (client phases). Retention / care plans | ✅ done |

Also done per the plan: reply detection with sequence auto-cancel,
contact **and** domain suppression, per-mailbox opt-in, daily caps, kill
switch, full activity log. Phase 4.5 state machine, Phase 4.6 contract,
Phase 4.7 invoice implemented and end-to-end tested (128 selftest checks).

Earlier phases: 1 (prospecting→outreach), 2 (mini-audit + report),
3 (follow-ups) ✅ — see history. All 16 sprints/phases are now built.
Sprint 8's autopilot stays dormant by design until a human completes the
real-world validation checklist on the sending machine — exactly the gate
the plan requires.