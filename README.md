# email-automation-trio SONU-MANU-SEEBA

**A personal Agency OS for a one-person web/design agency** — client-acquisition
module first, built so automation *assists* a human instead of impersonating one.

The **trio** is the three engines:

| Engine | What it does |
|---|---|
| **Prospector** | Lead intake (CSV/manual), email validation, duplicate & suppression checks, lead quality scoring (0–100) |
| **Auditor** | Fetches each prospect's website, extracts *grounded evidence* (load time, meta tags, viewport, CTA, pixel, analytics), overlays **real Lighthouse scores via PageSpeed Insights** when reachable (`PAGESPEED_API_KEY` env — free, optional; keyless also works at low volume), scores 5 areas, generates a **1-page mini-audit report** — the reason your email deserves attention |
| **Outreach** | Turns evidence into drafts (template / OpenAI / prompt-handoff), runs a **human approval queue**, sends only through the **safety engine**, schedules follow-ups, and stops instantly on any reply |

Around them: an **SQLite lead database** (the system's memory) and a
**safety engine** (its conscience).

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
4. **Per-contact STOP** — `stop-contact` → global suppression list, forever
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
python scripts/selftest.py    # 29 end-to-end checks against a scratch DB
```

## Compliance note

Cold outreach rules vary by jurisdiction (CAN-SPAM, GDPR/PECR, CASL, …).
This tool bakes in the mechanics (identity, honest subject lines, one-time
relevance basis, instant opt-out, permanent suppression) but **you** are
responsible for the rules that apply to you and your recipients. Keep volume
modest, lists clean, and get proper legal advice before scaling.

## Roadmap (per the design discussion)

- [x] Phase 1 — Lead → Research → Draft → human approval → outbox
- [x] Phase 2 — Mini-audit + 1-page report
- [x] Phase 3 — Follow-up scheduler with reply/opt-out cancellation
- [ ] Phase 4 — Quotations (price rules + human approval), contracts, invoices
- [ ] Phase 5 — Client onboarding + project tracking
- [ ] Phase 6 — Retention (maintenance retainers)
- [ ] Phase 7 — Playwright browser senders/researchers (opt-in, per-mailbox)
