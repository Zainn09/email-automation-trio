"""salesos — a personal Agency OS / sales machine.

The "trio" in email-automation-trio refers to the three engines:

1. PROSPECTOR — lead intake, validation, de-duplication, scoring
2. AUDITOR    — website research, mini-audits, 1-page reports
3. OUTREACH   — AI-assisted drafting, human approval queue, safe sending

Plus two shared layers: the SQLite lead database (the system's memory)
and the safety engine (kill switches, caps, suppression, reply-stop).
"""

__version__ = "0.1.0"
