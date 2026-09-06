# Real-world sender validation — the human checklist (gate for Sprint 8)

The implementation plan gates controlled automation on **real-world
validation of sender Sprints 5–7**: a visible login, a dry-run draft you can
see in Gmail, verified screenshots, and **one real send** that arrives.
Machines can't do this step for you — it exists precisely because offline
tests can't prove your mailbox, your IP and Google's live UI agree.

## What is already validated offline (no Google access needed)

`python scripts/validate_browser.py` drives the **real**
`PlaywrightGmailBackend` with a real Chromium against a local mock Gmail
(20 checks): fail-closed login detection, persistent-profile session reuse,
draft-composes-then-STOPS, Ctrl+Enter delivery integrity, unauthenticated
refusal, and screenshot artifacts. It runs wherever Playwright + Chromium
are installed; it skips cleanly otherwise. The core 128-check selftest stays
untouched.

> Environment note (2026-09-06, development sandbox): the sandbox that built
> the validation harness can reach GitHub/PyPI/npm but **not Google** — so
> the real-Gmail steps below were *not* run there and `sender_validated`
> correctly remains `0` everywhere except the machine where you complete
> this checklist. That is the fail-closed design doing its job.

## Prerequisites (your machine)

```bash
pip install playwright && playwright install chromium
python -m salesos.cli mailbox add you@gmail.com --backend playwright_send --cap 15
```

Read [SETUP-DELIVERABILITY.md](SETUP-DELIVERABILITY.md) first if this
mailbox will carry real campaigns.

## The checklist — run on the machine with the mailbox

Each step **records evidence in the `events` table**; `validate done` only
flips `sender_validated` when all three are recorded and you explicitly
confirm the real send arrived.

```bash
# 1. VISIBLE LOGIN — a Chrome window opens; sign in by hand, close the window.
python -m salesos.cli mailbox login you@gmail.com

# 2. LOGIN CHECK — must say logged_in: true (screenshot lands in data/sender_logs/)
python -m salesos.cli mailbox validate login you@gmail.com

# 3. DRY-RUN DRAFT — composes a labelled message and STOPS at a draft.
#    Then open Gmail → Drafts and SEE it. Verify data/sender_logs/*compose*.png.
python -m salesos.cli mailbox validate draft you@gmail.com --to you@gmail.com

# 4. ONE REAL SEND — sends one labelled message to YOURSELF.
#    Then check your inbox: it must actually arrive.
python -m salesos.cli mailbox validate send you@gmail.com --to you@gmail.com

# 5. GATE — records sender_validated=1 (Sprint 8 automation can now be enabled)
python -m salesos.cli mailbox validate done you@gmail.com --confirm-arrived

# Status any time / re-lock the gate:
python -m salesos.cli mailbox validate status
python -m salesos.cli mailbox validate reset
```

**If any step fails — stop.** The gate stays closed; nothing is lost. Use
`outbox` mode (the default) until the failing step is understood. Re-run
`validate reset` after changing mailbox, browser profile, or backend.

## After the checklist: Sprint 8 unlocks

Completing `validate done` is what the controlled autopilot waits for:

```bash
python -m salesos.cli automation enable     # arms it (refused before this point)
python -m salesos.cli automation tick       # one pass — drafts follow-ups, sends APPROVED only
```

If the Gmail session later dies, the autopilot's circuit breaker disarms
itself; run `mailbox login` again, then `automation enable`.

## What "verified screenshots" means

Every driver action writes a PNG to `data/sender_logs/` — login checks,
composes, sends. `scripts/validate_browser.py` checks them structurally
(valid PNG, real dimensions, non-blank pixel content). During this
checklist **you** are the visual verifier: open the PNGs from the steps
above and confirm they show your real Gmail, the real compose window, and
the real sent state. `mailbox validate status` records which steps hold.
