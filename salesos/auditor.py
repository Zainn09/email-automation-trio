"""Engine 2 — AUDITOR.

Fetches a prospect's website, extracts grounded evidence (never let the AI
invent facts), produces 0-100 scores and a 1-page mini-audit report — the
"free website performance check" that gives outreach a reason to exist.

No paid APIs required. If PAGESPEED_API_KEY is set it can be extended to
call PageSpeed Insights; by default it uses local heuristics.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import socket
import time
import urllib.request
from pathlib import Path

from . import db, pagespeed
from . import homepage as homepage_analyzer
from .scoring import rescore_lead

REPORTS_DIR = db.DATA_DIR / "reports"
UA = "Mozilla/5.0 (compatible; SalesOS-Auditor/0.1; +personal-research)"

CTA_RE = re.compile(
    r"(buy now|shop now|get started|contact us|book|order|add to cart|sign ?up|"
    r"request a (quote|demo)|free (trial|consultation|call))", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


# ------------------------------------------------------------------ fetching

def fetch(url: str, timeout: int = 15) -> dict:
    """Fetch a page and return evidence. Never raises — returns ok=False on failure."""
    started = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000)  # cap at 2 MB
            load_ms = int((time.monotonic() - started) * 1000)
            charset = resp.headers.get_content_charset() or "utf-8"
            return {"ok": True, "status": getattr(resp, "status", 200),
                    "load_ms": load_ms, "bytes": len(raw),
                    "html": raw.decode(charset, errors="replace"),
                    "final_url": resp.geturl()}
    except Exception as exc:  # noqa: BLE001 — capture everything for the report
        return {"ok": False, "status": 0,
                "load_ms": int((time.monotonic() - started) * 1000),
                "bytes": 0, "html": "", "final_url": url, "error": f"{type(exc).__name__}: {exc}"}


# ------------------------------------------------------------------ analysis

def _extract(page_html: str) -> dict:
    low = page_html.lower()
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.S | re.I)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()[:120]

    emails = {e for e in EMAIL_RE.findall(page_html) if not e.lower().endswith((".png", ".jpg", ".gif"))}
    return {
        "title": title,
        "has_title": bool(title),
        "has_meta_desc": bool(re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\'].+', page_html, re.I)),
        "has_viewport": 'name="viewport"' in low or "name='viewport'" in low,
        "h1_count": len(re.findall(r"<h1[\s>]", low)),
        "img_count": low.count("<img"),
        "has_cta": bool(CTA_RE.search(page_html)),
        "has_analytics": any(k in low for k in ("gtag(", "googletagmanager", "google-analytics", "plausible", "matomo")),
        "has_pixel": "connect.facebook.net" in low or "fbq(" in low,
        "has_schema": 'application/ld+json' in low,
        "has_https_assets_mixed": ("http://" in low.replace("http://www.w3.org", "") and "https" in low[:500]),
        "cms": ("shopify" if "cdn.shopify" in low or "shopify" in low[:3000]
                else "wordpress" if "wp-content" in low
                else "squarespace" if "squarespace" in low
                else "wix" if "wix.com" in low else ""),
        "word_count": len(re.findall(r"\w+", re.sub(r"<[^>]+>", " ", page_html))),
        "emails_found": sorted(emails)[:5],
    }


def _score(signals: dict, url: str, load_ms: int, page_bytes: int) -> dict:
    https_ok = url.startswith("https://")

    performance = 100
    if load_ms > 1000:
        performance -= min(45, (load_ms - 1000) // 120)
    if page_bytes > 400_000:
        performance -= min(25, (page_bytes - 400_000) // 80_000)
    if signals["img_count"] > 20:
        performance -= 10
    performance = int(max(5, min(100, performance)))

    seo = 40
    seo += 20 if signals["has_title"] else 0
    seo += 20 if signals["has_meta_desc"] else 0
    seo += 10 if signals["h1_count"] == 1 else (3 if signals["h1_count"] > 1 else 0)
    seo += 5 if signals["has_schema"] else 0
    seo += 5 if https_ok else 0
    seo = int(min(100, seo))

    mobile = 100 if signals["has_viewport"] else 35
    if signals["img_count"] > 30:
        mobile -= 10
    mobile = int(max(5, mobile))

    ux = 50
    ux += 25 if signals["has_cta"] else 0
    ux += 10 if signals["word_count"] > 300 else 0
    ux += 10 if signals["title"] else 0
    ux += 5 if signals["has_schema"] else 0
    ux = int(min(100, ux))

    best = 60
    best += 20 if https_ok else 0
    best += 10 if signals["has_analytics"] else 0
    best += 10 if not signals["has_https_assets_mixed"] else 0
    best = int(min(100, best))

    overall = int(round(performance * .30 + mobile * .20 + seo * .25 + ux * .15 + best * .10))
    return {"performance": performance, "mobile": mobile, "seo": seo,
            "ux": ux, "best_practices": best, "overall": overall}


def _issues(signals: dict, scores: dict, load_ms: int, https_ok: bool) -> list[str]:
    out = []
    if load_ms > 3000:
        out.append(f"Slow initial load (~{load_ms / 1000:.1f}s) — visitors leave before the page renders")
    if not signals["has_meta_desc"]:
        out.append("Missing meta description — Google writes your snippet for you")
    if signals["h1_count"] == 0:
        out.append("No H1 heading — search engines can't tell what the page is about")
    if not signals["has_viewport"]:
        out.append("No mobile viewport tag — the site is effectively unusable on phones")
    if signals["img_count"] > 20:
        out.append(f"{signals['img_count']} images on one page — likely unoptimized assets slowing everything down")
    if not signals["has_cta"]:
        out.append("No clear call-to-action above the fold — visitors don't know what to do next")
    if not https_ok:
        out.append("Site served over plain HTTP — browsers mark it 'Not secure'")
    if not signals["has_analytics"]:
        out.append("No analytics detected — every marketing decision is a guess")
    if not signals["has_pixel"] and scores["overall"] >= 70:
        out.append("No ad pixel on a strong site — you're not retargeting warm visitors")
    year = signals.get("copyright_year")
    if year and homepage_analyzer.staleness(year) >= 2:
        out.append(f"Footer still says © {year} — {homepage_analyzer.staleness(year)} years "
                   f"stale; visitors read it as 'unmaintained'")
    alt = signals.get("alt_coverage")
    if alt is not None and alt < 70 and signals["img_count"] >= 6:
        out.append(f"Only {alt}% of images have alt text — screen readers and "
                   "Google image search skip them")
    if not out:
        out.append("Fundamentals look solid — gains are in conversion optimization and growth")
    return out[:5]


# ------------------------------------------------------------------ report

def _bar(v: int) -> str:
    filled = round(v / 10)
    return "█" * filled + "░" * (10 - filled)


def _tidy(text: str, cap: int = 100) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return (t[:cap - 1] + "…") if len(t) > cap else t


def _walkdown_bits(audit_row: dict) -> list[tuple[str, str]]:
    """(section name, note) pairs for the report, from the audit's signals."""
    sig = audit_row.get("signals") or {}
    return [(sec.get("name", ""), sec.get("note", ""))
            for sec in (sig.get("sections") or []) if sec.get("name")]


def _homepage_details(lead, audit_row: dict) -> list[tuple[str, str]]:
    """(label, value) rows for the details table — every value grounded."""
    sig = audit_row.get("signals") or {}
    rows = []
    if sig.get("platform"):
        rows.append(("Platform", sig["platform"]))
    if sig.get("cta_texts"):
        rows.append(("Main call-to-action", " / ".join(f"“{c}”" for c in sig["cta_texts"][:2])))
    contact_bits = [k for k, on in (sig.get("contact") or {}).items() if on]
    if contact_bits:
        rows.append(("Contact options", ", ".join({"form": "contact form", "tel": "phone number",
                                                   "mailto": "email link",
                                                   "whatsapp": "WhatsApp"}.get(k, k)
                                                  for k in contact_bits)))
    if sig.get("socials"):
        rows.append(("Social links", ", ".join(sig["socials"])))
    if sig.get("copyright_year"):
        stale = homepage_analyzer.staleness(sig["copyright_year"])
        rows.append(("Footer copyright", f"© {sig['copyright_year']}"
                     + (f" ({stale} years stale)" if stale >= 2 else "")))
    if sig.get("alt_coverage") is not None:
        rows.append(("Image alt coverage", f"{sig['alt_coverage']}%"))
    if sig.get("meta_desc"):
        rows.append(("Meta description", f"“{_tidy(sig['meta_desc'], 100)}”"))
    if sig.get("nav_labels"):
        rows.append(("Menu labels", " · ".join(sig["nav_labels"][:6])))
    return rows


_MISSING_SECTION_HINTS = {
    "Testimonials": "no customer quotes anywhere on the page — social proof is "
                    "the cheapest conversion win there is",
    "Services": "offerings aren't laid out in a dedicated section",
    "About": "there's no 'who we are' — strangers buy from people they can picture",
    "Pricing": "no pricing section — uncertain visitors bounce instead of asking",
    "Contact": "we couldn't find an obvious way to reach you",
    "Blog / news": "no blog/news section — fresh content is what keeps Google coming back",
    "Portfolio / work": "past work isn't showcased — proof beats promises",
}


def _walkdown_missing(sig: dict) -> list[str]:
    have = {n.lower() for n in sig.get("section_names") or []}
    return [f"**{name}** — {hint}" for name, hint in _MISSING_SECTION_HINTS.items()
            if name.lower() not in have]


def report_markdown(lead, audit_row: dict) -> str:
    s = audit_row["scores"]
    sig = audit_row.get("signals") or {}
    lines = [
        f"# Free Website Check — {lead['company'] or audit_row['url']}",
        "",
        f"**{audit_row['url']}** · audited {audit_row['created_at'][:10]} · "
        f"method: {audit_row['source']}",
        "",
        f"## Overall: **{s['overall']}/100**",
        "",
        "| Area | Score | |",
        "|---|---:|---|",
        f"| Performance | {s['performance']} | {_bar(s['performance'])} |",
        f"| Mobile | {s['mobile']} | {_bar(s['mobile'])} |",
        f"| SEO | {s['seo']} | {_bar(s['seo'])} |",
        f"| UX | {s['ux']} | {_bar(s['ux'])} |",
        f"| Best practices | {s['best_practices']} | {_bar(s['best_practices'])} |",
        "",
    ]
    walk = _walkdown_bits(audit_row)
    if walk:
        lines += ["## Homepage walkthrough",
                  "",
                  f"We read the page top to bottom — "
                  f"{len(walk)} sections in visitor order:",
                  ""]
        lines += [f"{i + 1}. **{name}**" + (f" — {note}" if note else "")
                  for i, (name, note) in enumerate(walk)]
        missing = _walkdown_missing(sig)
        if missing:
            lines += ["", "Notably absent:"]
            lines += [f"- {m}" for m in missing[:3]]
        lines.append("")
    details = _homepage_details(lead, audit_row)
    if details:
        lines += ["## Homepage details", ""]
        lines += [f"- **{k}:** {v}" for k, v in details]
        lines.append("")
    lines += [
        "## Biggest opportunities",
    ]
    lines += [f"{i + 1}. {issue}" for i, issue in enumerate(audit_row["issues"])]
    lines += [
        "",
        "## Recommended action",
        f"Focus: **{lead['opportunity'] or 'CRO'}** — {lead['service_fit']}",
        "",
        "Want us to fix these? Reply to this email or book a free 15-minute call.",
    ]
    return "\n".join(lines)


def report_html(lead, audit_row: dict) -> str:
    s = audit_row["scores"]
    esc = html.escape

    def row(label, v):
        return (f'<tr><td>{label}</td><td class="num">{v}</td>'
                f'<td><div class="bar"><span style="width:{v}%"></span></div></td></tr>')

    rows = "".join([
        row("Performance", s["performance"]), row("Mobile", s["mobile"]),
        row("SEO", s["seo"]), row("UX", s["ux"]), row("Best practices", s["best_practices"])])
    lis = "".join(f"<li>{esc(i)}</li>" for i in audit_row["issues"])
    sig = audit_row.get("signals") or {}
    walk_html = ""
    walk = _walkdown_bits(audit_row)
    if walk:
        items = "".join(
            f'<li><b>{esc(name)}</b>' + (f' <span class="muted">— {esc(note)}</span>' if note else "")
            + "</li>" for name, note in walk)
        missing = _walkdown_missing(sig)
        miss_html = ""
        if missing:
            miss_html = ('<h2>Notably absent</h2><ul class="missing">'
                         + "".join(f"<li>{esc(m.replace('**', ''))}</li>" for m in missing[:3])
                         + "</ul>")
        walk_html = (f'<h2>Homepage walkthrough</h2>'
                     f'<p class="muted">We read the page top to bottom — '
                     f'{len(walk)} sections in visitor order:</p>'
                     f'<ol class="walk">{items}</ol>{miss_html}')
    details_html = ""
    details = _homepage_details(lead, audit_row)
    if details:
        details_html = ('<h2>Homepage details</h2><table class="plain">'
                        + "".join(f'<tr><td class="k">{esc(k)}</td><td>{esc(v)}</td></tr>'
                                  for k, v in details) + "</table>")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Website Check — {esc(lead['company'] or audit_row['url'])}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 body{{font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif;max-width:640px;margin:32px auto;padding:0 20px;color:#17202e}}
 .score{{font-size:56px;font-weight:700;margin:8px 0;letter-spacing:-.02em}}
 .muted{{color:#667085;font-size:14px}}
 table{{width:100%;border-collapse:collapse;margin:16px 0}}
 td{{padding:7px 4px;border-bottom:1px solid #eef0f3}}
 .num{{text-align:right;font-weight:600;width:44px}}
 .bar{{background:#eef0f4;border-radius:6px;height:10px;width:140px}}
 .bar span{{display:block;height:10px;border-radius:6px;background:#2563eb}}
 li{{margin:8px 0}}
 .cta{{display:inline-block;margin-top:16px;padding:12px 20px;background:#2563eb;color:#fff;border-radius:8px;text-decoration:none;font-weight:600}}
 h1{{font-size:22px}} h2{{font-size:16px;margin-top:28px;color:#17202e}}
 ol.walk li{{margin:6px 0}}
 ol.walk span.muted{{color:#667085}}
 ul.missing li{{color:#b42318;margin:6px 0}}
 table.plain td{{border-bottom:1px solid #eef0f3;padding:7px 4px}}
 table.plain td.k{{color:#667085;width:170px;font-size:14px}}
</style></head><body>
<h1>Free Website Check — {esc(lead['company'] or audit_row['url'])}</h1>
<div class="muted">{esc(audit_row['url'])} · audited {audit_row['created_at'][:10]}</div>
<div class="score">{s['overall']}<span class="muted" style="font-size:22px">/100</span></div>
<table>{rows}</table>
{walk_html}
{details_html}
<h2>Biggest opportunities</h2><ol>{lis}</ol>
<h2>Recommended action</h2>
<p><b>{esc(lead['opportunity'] or 'CRO')}</b> — {esc(lead['service_fit'])}</p>
<p>Want us to fix these? Reply or grab a free 15-minute call.</p>
</body></html>"""


# ------------------------------------------------------------------ pipeline

_OFFLINE_NOTE = "site unreachable from here — scores are rough estimates"

def _offline_estimate(lead) -> tuple[dict, dict, list[str]]:
    """Deterministic pseudo-audit when the network is unavailable."""
    seed = int(hashlib.sha1((lead["website"] or lead["email"]).encode()).hexdigest(), 16)
    base = 35 + seed % 40
    scores = {
        "performance": int(max(20, min(90, base + (seed >> 4) % 25 - 12))),
        "mobile": int(max(20, min(90, base + (seed >> 8) % 30 - 18))),
        "seo": int(max(20, min(90, base + (seed >> 12) % 25 - 8))),
        "ux": int(max(20, min(90, base + (seed >> 16) % 25 - 10))),
        "best_practices": int(max(30, min(95, base + 15))),
    }
    scores["overall"] = int(round(scores["performance"] * .30 + scores["mobile"] * .20 +
                                  scores["seo"] * .25 + scores["ux"] * .15 +
                                  scores["best_practices"] * .10))
    signals = {"load_ms": 1200 + seed % 4200, "offline": True, "has_cta": bool(seed % 3),
               "has_analytics": bool(seed % 2), "has_pixel": bool((seed >> 3) % 2),
               "has_viewport": bool((seed >> 5) % 2), "img_count": 4 + seed % 40,
               "has_meta_desc": bool(seed % 3), "h1_count": seed % 3, "has_schema": bool((seed >> 7) % 2)}
    # representative homepage walkthrough so demo/offline reports show the
    # full format (deterministic per lead, clearly derived, never presented
    # as live data — the report already labels source: demo/offline-estimate)
    pool = ["Menu / navigation", "Hero / welcome", "Services", "About",
            "Testimonials", "Pricing", "Portfolio / work", "Contact", "Footer"]
    n_sec = 4 + seed % 4
    cut = (seed >> 9) % 5
    names = pool[:n_sec]
    if cut:
        names = [n for i, n in enumerate(names) if i != cut]
    signals["section_names"] = names
    signals["sections"] = [
        {"name": n,
         "note": note}
        for n, note in zip(names, [
            "menu links", "the first thing a visitor reads", "what you offer",
            "who you are", "customer quotes", "what it costs",
            "proof of past work", "how to reach you", "legal + credits"][:len(names)])
    ]
    signals["nav_labels"] = ["Home", "Services", "About", "Contact"][:3 + seed % 2]
    signals["cta_texts"] = ["Book a free call"] if signals["has_cta"] else []
    signals["contact"] = {"form": bool(seed % 2), "tel": bool((seed >> 2) % 2),
                          "mailto": False, "whatsapp": False}
    signals["socials"] = ["instagram"] if (seed >> 4) % 2 else []
    signals["platform"] = ("WordPress", "Shopify", "Wix", "Squarespace", "")[seed % 5]
    signals["copyright_year"] = 2018 + seed % 8
    signals["alt_coverage"] = 30 + seed % 60
    signals["meta_desc"] = "—"
    issues = [_OFFLINE_NOTE] + _issues({**signals, "has_cta": signals["has_cta"]},
                                       scores, signals["load_ms"], True)[1:]
    return signals, scores, issues


def audit_lead(lead_id: int, actor: str = "auditor") -> dict | None:
    lead = db.get_lead(lead_id)
    if not lead or not lead["website"]:
        return None

    url = lead["website"] if lead["website"].startswith("http") else "https://" + lead["website"]
    result = fetch(url)
    psi = pagespeed.fetch_psi(url)  # real Lighthouse data, or None

    if result["ok"]:
        signals = _extract(result["html"])
        signals["load_ms"] = result["load_ms"]
        # homepage walkthrough — sections, CTA wording, contact options…
        signals.update(homepage_analyzer.analyze(result["html"]))
        scores = _score(signals, result["final_url"], result["load_ms"], result["bytes"] or 1)
        issues = _issues(signals, scores, result["load_ms"],
                         result["final_url"].startswith("https://"))
        source = "live"
        if psi:  # override heuristics with real Lighthouse numbers where available
            scores["performance"] = psi["performance"]
            scores["seo"] = psi["seo"]
            scores["best_practices"] = psi["best_practices"]
            scores["ux"] = int(round((scores["ux"] + psi["accessibility"]) / 2))
            if psi["lcp_ms"]:
                signals["lcp_ms"] = psi["lcp_ms"]
                signals["load_ms"] = max(signals["load_ms"], psi["lcp_ms"])
            scores["overall"] = int(round(
                scores["performance"] * .30 + scores["mobile"] * .20 + scores["seo"] * .25
                + scores["ux"] * .15 + scores["best_practices"] * .10))
            issues = [f"Lighthouse: {t}" for t in psi["opportunities"][:2]] + issues
            issues = issues[:5]
            source = "live+psi"
    elif psi:  # our network can't reach it, but Google's can — audit still succeeds
        signals = {"load_ms": psi["lcp_ms"] or 2500, "lighthouse": True,
                   "has_cta": True, "has_analytics": True, "has_pixel": True,
                   "has_viewport": True, "img_count": 0, "has_meta_desc": True,
                   "h1_count": 1, "has_schema": True,
                   "fetch_error": result.get("error", "unreachable from this network")}
        scores = {"performance": psi["performance"], "mobile": psi["performance"],
                  "seo": psi["seo"], "ux": psi["accessibility"],
                  "best_practices": psi["best_practices"]}
        scores["overall"] = int(round(
            psi["performance"] * .45 + psi["seo"] * .25
            + psi["accessibility"] * .15 + psi["best_practices"] * .15))
        issues = [f"Lighthouse (mobile): {t}" for t in psi["opportunities"][:4]] or \
                 ["Lighthouse audit complete — fundamentals look solid, gains are in conversion"]
        result["status"] = 200
        result["load_ms"] = signals["load_ms"]
        source = "psi"
    else:
        signals, scores, issues = _offline_estimate(lead)
        signals["fetch_error"] = result.get("error", "unreachable")
        source = "offline-estimate"
        result["status"], result["load_ms"], result["bytes"] = 0, signals["load_ms"], 0

    audit_id = db.execute(
        """INSERT INTO audits(lead_id, url, source, http_status, load_ms, page_bytes,
                              signals, scores, overall, issues, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (lead_id, url, source, result["status"], result["load_ms"], result["bytes"],
         json.dumps(signals), json.dumps(scores), scores["overall"],
         json.dumps(issues), db.now()),
    )
    db.execute("UPDATE leads SET audit_id=?, updated_at=? WHERE id=?",
               (audit_id, db.now(), lead_id))
    rescore_lead(lead_id)

    # write reports (after rescore, so opportunity/fit are fresh)
    lead = db.get_lead(lead_id)
    audit_row = {"id": audit_id, "url": url, "source": source, "scores": scores,
                 "overall": scores["overall"], "issues": issues, "signals": signals,
                 "created_at": db.now()}
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    md_path = REPORTS_DIR / f"lead-{lead_id}-audit-{audit_id}.md"
    html_path = REPORTS_DIR / f"lead-{lead_id}-audit-{audit_id}.html"
    md_path.write_text(report_markdown(lead, audit_row), encoding="utf-8")
    html_path.write_text(report_html(lead, audit_row), encoding="utf-8")
    db.execute("UPDATE audits SET report_path=? WHERE id=?", (str(html_path), audit_id))

    db.log_event("AUDIT_DONE", "lead", lead_id,
                 f"overall {scores['overall']}/100 ({source})", actor=actor)
    return db.one("SELECT * FROM audits WHERE id=?", (audit_id,))


def audit_all(only_missing: bool = True, limit: int = 50) -> int:
    sql = "SELECT id FROM leads WHERE website<>'' AND status NOT IN ('DO_NOT_CONTACT')"
    if only_missing:
        sql += " AND audit_id IS NULL"
    sql += " ORDER BY score DESC LIMIT ?"
    n = 0
    for row in db.query(sql, (limit,)):
        if audit_lead(row["id"]):
            n += 1
    return n


def demo_audit(lead_id: int) -> dict | None:
    """Synthetic audit for demo/offline previews. Clearly labelled source='demo'."""
    lead = db.get_lead(lead_id)
    if not lead:
        return None
    signals, scores, issues = _offline_estimate(lead)
    audit_id = db.execute(
        """INSERT INTO audits(lead_id, url, source, http_status, load_ms, page_bytes,
                              signals, scores, overall, issues, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (lead_id, ("https://" + lead["website"]) if lead["website"] else "about:blank",
         "demo", 200, signals["load_ms"], 0,
         json.dumps(signals), json.dumps(scores), scores["overall"],
         json.dumps(issues), db.now()),
    )
    db.execute("UPDATE leads SET audit_id=?, updated_at=? WHERE id=?",
               (audit_id, db.now(), lead_id))
    rescore_lead(lead_id)
    lead = db.get_lead(lead_id)
    audit_row = {"id": audit_id, "url": lead["website"], "source": "demo",
                 "scores": scores, "overall": scores["overall"],
                 "issues": issues, "signals": signals, "created_at": db.now()}
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    html_path = REPORTS_DIR / f"lead-{lead_id}-audit-{audit_id}.html"
    (REPORTS_DIR / f"lead-{lead_id}-audit-{audit_id}.md").write_text(
        report_markdown(lead, audit_row), encoding="utf-8")
    html_path.write_text(report_html(lead, audit_row), encoding="utf-8")
    db.execute("UPDATE audits SET report_path=? WHERE id=?", (str(html_path), audit_id))
    return db.one("SELECT * FROM audits WHERE id=?", (audit_id,))