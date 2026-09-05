"""PageSpeed Insights integration — real Lighthouse scores when reachable.

Free API. Works WITH or without a key (keyed gets a saner quota):
    https://console.developers.google.com → enable "PageSpeed Insights API"
    → export PAGESPEED_API_KEY=...

Key advantage for real usage: even when *our* network can't reach the
prospect's site, Google's servers usually can — so audits still work.
Every function returns None on failure and never raises; the auditor
falls back to local heuristics.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def fetch_psi(url: str, strategy: str = "mobile", timeout: int = 45) -> dict | None:
    """Returns {'performance','seo','best_practices','accessibility',
    'lcp_ms','cls','opportunities': [...]} on a 0-100 scale, or None."""

    api_key = os.environ.get("PAGESPEED_API_KEY", "")
    params = {"url": url, "strategy": strategy,
              "category": ["performance", "seo", "best-practices", "accessibility"]}
    if api_key:
        params["key"] = api_key

    query = urllib.parse.urlencode(params, doseq=True)
    try:
        req = urllib.request.Request(f"{ENDPOINT}?{query}",
                                     headers={"User-Agent": "SalesOS/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except Exception:
        return None

    try:
        cats = data["lighthouseResult"]["categories"]
        audits = data["lighthouseResult"].get("audits", {})
        def pct(key):
            return int(round((cats[key]["score"] or 0) * 100))

        opportunities = []
        for key, audit in audits.items():
            details = audit.get("details", {})
            if details.get("type") == "opportunity" and (audit.get("score") or 0) < 0.9:
                savings = details.get("overallSavingsMs", 0)
                opportunities.append((int(savings), audit.get("title", key)))
        opportunities.sort(reverse=True)

        return {
            "performance": pct("performance"),
            "seo": pct("seo"),
            "best_practices": pct("best-practices"),
            "accessibility": pct("accessibility"),
            "lcp_ms": int((audits.get("largest-contentful-paint", {})
                           .get("numericValue") or 0)),
            "cls": round((audits.get("cumulative-layout-shift", {})
                          .get("numericValue") or 0), 3),
            "opportunities": [title for _, title in opportunities[:4]],
        }
    except (KeyError, TypeError, ValueError):
        return None
