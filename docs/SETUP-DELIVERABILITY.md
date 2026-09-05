# Deliverability & DNS setup — do this BEFORE your first campaign

Your #1 practical risk isn't building the system; it's landing in spam and
burning your domain. This is the pre-flight checklist the system assumes
you've completed.

## 1. Separate identities

| Domain/mailbox | Used for | Never used for |
|---|---|---|
| `youragency.com` | contracts, invoices, client work | cold outreach |
| outreach mailbox(es) | prospecting | client communication |

Don't buy lookalike domains to *evade* filters — use a legitimate business
identity and keep volume honest. Each mailbox = one real identity.

## 2. DNS authentication (prerequisite, not optional)

For every sending domain, add:

- **SPF** — TXT record: `v=spf1 include:_spf.google.com ~all`
  (include your provider; one SPF record only)
- **DKIM** — enable in Google Workspace / your provider, paste the generated TXT record
- **DMARC** — TXT record on `_dmarc.yourdomain.com`:
  `v=DMARC1; p=quarantine; rua=mailto:postmaster@yourdomain.com; fo=1`
  (start with `p=none` for a week to watch reports, then quarantine)

Verify: `dig TXT yourdomain.com`, plus a mail-tester service score ≥ 9/10.
The outreach system will happily send without these — **don't let it.**

## 3. Mailbox warmup (new domains)

| Week | Max cold emails/day per mailbox |
|---|---|
| 1 | 5–10 (mostly to people who'll reply) |
| 2 | 15 |
| 3 | 25 |
| 4+ | 30–40 ceiling — grow by adding relevance, not volume |

Spread sends across the day. Set the campaign `daily_cap` in the dashboard
to match the week you're in — the safety engine enforces it even if a bug
or a bad day tells you to send 500.

## 4. Tripwires — pause when you see these

- **Bounce rate > 3%** on a batch → stop, clean the list, resume
- **Any spam complaint** → stop that campaign, review targeting and copy
- **"Please stop"** → `stop-contact` immediately (the suppression list is forever)
- Open/reply rates near zero for 2 weeks → the list or the angle is wrong, not the schedule

## 5. List hygiene (the Lead Validation Layer)

Run every batch through the pipeline, not around it:
`import → validation → duplicate check → suppression check → score → audit → draft`.
Re-importing your full CSV is always safe: dupes and suppressed addresses
are rejected automatically.

## 6. Copy rules that keep you out of spam

- Plain text, 90–130 words (the copy engine's default)
- One honest subject line; no clickbait, no ALL CAPS
- ≤ 1 link (ideally none in the first touch — offer to *send* the report)
- Real opt-out sentence in the footer (built into every draft)
- Grounded personalization only — business observations from the audit,
  never personal/social details

## 7. Legal floor

Different rules apply by recipient location (CAN-SPAM, GDPR/PECR, CASL…).
The drafts include identity + a working opt-out; the suppression list makes
it permanent. For real volume, have a qualified professional review your
templates and your legal basis for each region you target.
