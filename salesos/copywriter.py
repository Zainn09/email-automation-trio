"""Copy engine — turns grounded audit evidence into outreach drafts.

Three providers, chosen by the `copy_mode` setting:

* template — offline, deterministic, always available. Uses only real
  signals from the audit so nothing is ever hallucinated.
* openai   — calls an OpenAI-compatible chat endpoint (OPENAI_API_KEY,
  optional OPENAI_BASE_URL/OPENAI_MODEL). Falls back to template on error.
* handoff  — writes a paste-ready prompt into data/prompts/ for the
  Playwright→ChatGPT/Gemini workflow; the draft body remains the template
  version so the queue is never blocked.

Either way: AI proposes, the human approves. Nothing sends itself without
passing the approval queue and the safety engine.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from . import db

PROMPTS_DIR = db.DATA_DIR / "prompts"

SERVICE_SUBJECTS = {
    "PERFORMANCE": "Quick question about {site}'s speed",
    "SEO": "{company} — a few SEO gaps I spotted",
    "CRO": "An idea for {company}'s pages",
    "META_ADS": "Scaling {company} with paid social?",
    "WEB_REDESIGN": "{company}'s website — first impressions",
    "NEW_WEBSITE": "A website for {company}?",
    "MAINTENANCE": "Keeping {company}'s site healthy",
    "default": "A thought about {site}",
}


def evidence_block(lead, audit) -> str:
    """The structured facts AI is allowed to use. Evidence first, copy second."""
    lines = [
        f"WEBSITE: {lead['website'] or 'none'}",
        f"COMPANY: {lead['company'] or 'unknown'}",
        f"CONTACT: {lead['contact_name'] or 'unknown'}",
        f"INDUSTRY: {lead['industry'] or 'unknown'}",
    ]
    if audit:
        sig = json.loads(audit["signals"] or "{}")
        scores = json.loads(audit["scores"] or "{}")
        lines += [
            f"OVERALL SCORE: {audit['overall']}/100",
            f"PERFORMANCE: {scores.get('performance', '?')}  MOBILE: {scores.get('mobile', '?')}  "
            f"SEO: {scores.get('seo', '?')}  UX: {scores.get('ux', '?')}",
            f"LOAD TIME: {sig.get('load_ms', '?')}ms  CMS: {sig.get('cms') or 'unknown'}",
            "OBSERVED ISSUES:",
        ]
        lines += [f"- {i}" for i in json.loads(audit["issues"] or "[]")]
    else:
        lines.append("AUDIT: not run yet")
    lines += [f"RECOMMENDED SERVICE: {lead['opportunity'] or 'general'}",
              f"SERVICE FIT: {lead['service_fit'] or 'unknown'}"]
    return "\n".join(l)


def _footer() -> str:
    agency = db.get_setting("agency_name", "my agency")
    site = db.get_setting("agency_site", "")
    booking = db.get_setting("booking_link", "")
    lines = ["--",
             f"You're getting this one-time note because I came across your site publicly. "
             f"If it's not relevant, just reply \"no thanks\" and I won't reach out again.",
             f"{agency}" + (f" · {site}" if site else "")]
    if booking:
        lines.insert(1, f"Grab 15 minutes here if easier: {booking}")
    return "\n".join(lines)


def _template(lead, audit) -> tuple[str, str]:
    name = lead["contact_name"].split()[0] if lead["contact_name"] else "there"
    company = lead["company"] or lead["website"] or "your business"
    site = lead["website"] or "your site"
    service = lead["opportunity"] or "default"

    subject = SERVICE_SUBJECTS.get(service, SERVICE_SUBJECTS["default"]).format(
        company=company, site=site)

    obs = []
    if audit:
        issues = [i for i in json.loads(audit["issues"] or "[]")
                  if not i.lower().startswith("site unreachable")]
        scores = json.loads(audit["scores"] or "{}")
        obs = issues[:2]
        score_line = (f"I ran a free performance check on {site} — it scored "
                      f"{audit['overall']}/100 overall (mobile {scores.get('mobile', '?')}, "
                      f"SEO {scores.get('seo', '?')}).")
    else:
        score_line = f"I took a quick look at {site}."

    opener = obs[0][0].lower() + obs[0][1:] if obs else "a few opportunities to improve the site"
    second = f" I also noticed: {obs[1][0].lower() + obs[1][1:]}" if len(obs) > 1 else ""

    body = (
        f"Hi {name},\n\n"
        f"I was looking at {site} and noticed {opener}.{second}\n\n"
        f"{score_line}\n\n"
        f"I put together a short 1-page report on what I'd change — happy to send it over, "
        f"or walk you through it in a quick 15-minute call, no strings attached.\n\n"
        f"Worth a look?\n\n"
        f"Best,\n{db.get_setting('from_name', 'Me')}\n\n"
        f"{_footer()}"
    )
    return subject, body


def _openai(lead, audit) -> tuple[str, str] | None:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return None
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    system = (
        "You write short, honest, plain-spoken cold outreach emails for a one-person web agency. "
        "Rules: 90-130 words; grounded ONLY in the facts provided — never invent achievements, "
        "redesigns, products, or personal details; business-relevant observations only; one clear "
        "CTA (offer the free 1-page report or a 15-minute call); no hype, no exclamation marks, "
        "no emojis. Output JSON {\"subject\": ..., \"body\": ...}."
    )
    from_name = db.get_setting("from_name", "the sender")
    user = (f"Facts:\n{evidence_block(lead, audit)}\n\n"
            f"Sign off as {from_name}. First name greeting if a contact name exists, else 'Hi there'.")
    payload = json.dumps({
        "model": model, "temperature": 0.6,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
    }).encode()
    try:
        req = urllib.request.Request(f"{base}/chat/completions", data=payload,
                                     headers={"Authorization": f"Bearer {key}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode())
        content = json.loads(data["choices"][0]["message"]["content"])
        body = str(content["body"]).strip() + "\n\n" + _footer()
        return str(content["subject"]).strip(), body
    except Exception as exc:  # noqa: BLE001
        db.log_event("AI_FALLBACK", detail=f"openai provider failed: {exc}; using template",
                     actor="copywriter")
        return None


def _handoff(lead, audit) -> None:
    """Write a paste-ready prompt for the Playwright→ChatGPT/Gemini workflow."""
    PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
    path = PROMPTS_DIR / f"lead-{lead['id']}-prompt.txt"
    path.write_text(
        "Write a short cold outreach email (90-130 words, one CTA, no hype) using ONLY "
        "these verified facts:\n\n" + evidence_block(lead, audit) +
        f"\n\nSign off as {db.get_setting('from_name', 'me')}.",
        encoding="utf-8")
    db.log_event("PROMPT_HANDOFF", "lead", lead["id"], str(path), actor="copywriter")


def generate(lead, audit, mode: str | None = None) -> dict:
    mode = mode or db.get_setting("copy_mode", "template")
    if mode == "openai":
        result = _openai(lead, audit)
        if result:
            return {"subject": result[0], "body": result[1], "provider": "openai"}
    elif mode == "handoff":
        _handoff(lead, audit)
    subject, body = _template(lead, audit)
    return {"subject": subject, "body": body, "provider": f"template({'via ' + mode if mode != 'template' else 'direct'})"}


FOLLOW_UPS = {
    1: ("10-minute favour?",
        "Hi {name},\n\nJust bumping this up in case it got buried — the quick check I ran on "
        "{site} is still sitting in my outbox.\n\nTop finding: {issue}\n\nWant me to send the "
        "1-pager over?\n\nBest,\n{sender}\n\n{footer}"),
    2: ("Closing the tab on this",
        "Hi {name},\n\nLast note from me — I'll close the loop and won't keep nudging.\n\nIf "
        "{site}'s {focus} ever becomes a priority, the report is yours whenever you want it.\n\n"
        "All the best either way,\n{sender}\n\n{footer}"),
}


def follow_up(lead, n: int) -> dict:
    audit = db.one("SELECT * FROM audits WHERE id=?", (lead["audit_id"],)) if lead["audit_id"] else None
    issue = "a few quick wins on the site"
    if audit:
        issues = [i for i in json.loads(audit["issues"] or "[]")
                  if not i.lower().startswith("site unreachable")]
        if issues:
            issue = issues[0]
    name = lead["contact_name"].split()[0] if lead["contact_name"] else "there"
    tmpl = FOLLOW_UPS.get(min(n, 2), FOLLOW_UPS[2])
    body = tmpl[1].format(name=name, site=lead["website"] or "your site",
                          issue=issue, sender=db.get_setting("from_name", "Me"),
                          focus=(lead["opportunity"] or "website").lower().replace("_", " "),
                          footer=_footer())
    return {"subject": f"Re: {tmpl[0]}", "body": body, "provider": "template(follow-up)"}
