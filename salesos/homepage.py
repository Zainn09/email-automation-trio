"""Homepage structure analyzer — turns raw HTML into a named-section map.

Zero third-party APIs: this module reads the SAME html the auditor already
fetched and answers "what sections does this homepage actually have?" —
because a report that says 'your Services, Testimonials and Contact
sections…' is personal in a way no generic score can be.

What it extracts (all grounded, all local):

* sections in reading order — each classified to a canonical name
  (Hero, Services, About, Portfolio, Testimonials, Pricing, Team, Blog,
  FAQ, Contact, Menu, Footer) from its heading text, or structurally
  (blockquote → Testimonials, form → Contact, image cluster → Gallery)
* nav menu labels (the site's own vocabulary)
* CTA wording — the actual button/link text, not just "has a CTA"
* contact options: form, tel:, mailto:, WhatsApp
* social links, platform hints (generator meta / CDN fingerprints),
  copyright year from the footer, image alt-text coverage, lang, meta
  description text

Never raises; a messy or hostile page yields partial results.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from html.parser import HTMLParser

# heading keyword → canonical section name (first match wins)
SECTION_KEYWORDS = [
    (r"testimonial|review|what (our |clients|customers)|clients say|kind words",
     "Testimonials"),
    (r"^menu|^navigation|^home$", "Menu"),
    (r"service|what we do|offering|solution|capabilit", "Services"),
    (r"about|our story|who we are|story|mission", "About"),
    (r"portfolio|our work|projects|case stud|gallery|recent work", "Portfolio / work"),
    (r"pricing|plans|packages|rates|tiers|from \$", "Pricing"),
    (r"team|crew|our people|staff|founder", "Team"),
    (r"blog|news|articles|journal|updates|press", "Blog / news"),
    (r"faq|questions|frequently asked", "FAQ"),
    (r"contact|get in touch|reach us|book|appointment|enquir|inquir", "Contact"),
    (r"shop|store|products|catalog|collection", "Shop / products"),
    (r"hero|welcome|hello|hi[,!]|let'?s", "Hero"),
]

SOCIAL_HOSTS = ("facebook.com", "instagram.com", "linkedin.com", "twitter.com",
                "x.com", "tiktok.com", "youtube.com", "pinterest.com",
                "wa.me", "whatsapp.com", "m.me")
PLATFORM_HINTS = [
    ("cdn.shopify", "Shopify"), ("shopify.theme", "Shopify"),
    ("wp-content", "WordPress"), ("wp:json", "WordPress"),
    ("squarespace", "Squarespace"), ("wix.com", "Wix"),
    ("webflow", "Webflow"), ("godaddy", "GoDaddy Builder"),
    ("framer", "Framer"), ("ghost.org", "Ghost"),
]
CTA_TEXT_RE = re.compile(
    r"(buy now|shop now|get started|book|order now|add to cart|sign ?up|subscribe|"
    r"request a (quote|demo)|free (trial|consultation|call)|contact us|"
    r"get a (quote|quote)|schedule|call now|buy tickets|donate|learn more|view (our )?work|"
    r"see (our )?(work|pricing|services)|start (now|today|free))", re.I)
YEAR_RE = re.compile(r"(?:©|&copy;|\(c\)|copyright)\D{0,20}(20\d{2})", re.I)


def _classify_heading(text: str) -> str | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    for pattern, name in SECTION_KEYWORDS:
        if re.search(pattern, t):
            return name
    return None


def _tidy(text: str, cap: int = 60) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return (t[:cap - 1] + "…") if len(t) > cap else t


class _Walk(HTMLParser):
    """Single pass over the HTML, accumulating blocks + global signals."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_ignore = 0            # script/style/title text is not content
        self.skip_depth = 0
        self.stack = []               # open tags
        self.current = self._new_block()
        self.blocks = []
        self.nav_labels, self.cta_texts = [], []
        self.links = []
        self.socials, self.tels, self.mailtos, self.whatsapp = set(), 0, 0, 0
        self.img_total, self.img_with_alt = 0, 0
        self.forms = 0
        self.meta_desc, self.generator, self.lang = "", "", ""
        self.og, self.favicon = False, False
        self.footer_text = ""
        self.quotes = 0

    # ------------------------------------------------------------- helpers
    def _new_block(self, tag: str = "content", heading: str = ""):
        return {"tag": tag, "heading": heading, "words": 0, "imgs": 0,
                "img_no_alt": 0, "form": False, "quote": False, "in_nav": False,
                "list_items": 0, "_buf": []}

    def _flush(self):
        b = self.current
        if b["heading"] or b["tag"] in ("header", "nav", "footer") or \
                b["words"] or b["imgs"] or b["form"]:
            self.blocks.append(b)
        self.current = self._new_block()

    def _text_flush_to_block(self, text: str):
        self.current["_buf"].append(text)
        words = len(re.findall(r"\w+", text))
        if words:
            self.current["words"] += words
        if self.current["tag"] == "footer":
            self.footer_text += " " + text

    # ------------------------------------------------------------- parser
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.stack.append(tag)
        if tag in ("script", "style", "noscript", "svg", "head"):
            self.in_ignore += 1
            if tag == "head":
                self._in_head = True
            return
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"][:12]
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            content = a.get("content") or ""
            if name == "description" and not self.meta_desc:
                self.meta_desc = _tidy(content, 160)
            elif name == "generator":
                self.generator = _tidy(content, 40)
            elif name.startswith("og:"):
                self.og = True
            elif name in ("favicon", "shortcut icon") or a.get("rel") == "icon":
                self.favicon = True
            return
        if tag == "link" and (a.get("rel") or "").lower().find("icon") >= 0:
            self.favicon = True
            return

        if tag in ("header", "nav"):
            self._flush()
            self.current = self._new_block(tag)
            self.current["in_nav"] = True
            if tag == "nav":
                self._nav_open = True
        elif tag == "footer":
            self._flush()
            self.current = self._new_block("footer")
        elif tag in ("section", "article", "main", "aside"):
            # keep the section boundary, but don't hard-flush a tiny one-liner
            self._flush()
            self.current = self._new_block(tag)
        elif tag in ("h1", "h2", "h3"):
            self._flush()
            self.current = self._new_block("heading", heading=" ")  # filled on close
            self.current["_h"] = tag
        elif tag == "blockquote":
            self.current["quote"] = True
            self.quotes += 1
        elif tag == "form":
            self.forms += 1
            self.current["form"] = True
        elif tag in ("input", "textarea"):
            self.current["form"] = True
        elif tag == "img":
            self.img_total += 1
            self.current["imgs"] += 1
            alt = (a.get("alt") or "").strip()
            if alt:
                self.img_with_alt += 1
            else:
                self.current["img_no_alt"] += 1
        elif tag == "a":
            href = a.get("href") or ""
            low = href.lower()
            self.links.append(href)
            if low.startswith("tel:"):
                self.tels += 1
            elif low.startswith("mailto:"):
                self.mailtos += 1
            elif "wa.me" in low or "whatsapp" in low:
                self.whatsapp += 1
            if any(h in low for h in SOCIAL_HOSTS):
                self.socials.add(next(s for s in SOCIAL_HOSTS if s in low).split(".")[0])
            self._pending_link = href
        elif tag == "li":
            self.current["list_items"] += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "head"):
            self.in_ignore = max(0, self.in_ignore - 1)
            return
        if tag in ("h1", "h2", "h3") and self.current.get("_h") == tag:
            self.current["heading"] = _tidy(" ".join(self.current["_buf"]), 80)
        if tag in ("header", "nav", "footer", "section", "article", "main", "aside",
                   "h1", "h2", "h3"):
            self._flush()
        if self.stack and tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self.in_ignore:
            return
        text = data.strip()
        if not text:
            return
        self._text_flush_to_block(text)
        # CTA + nav label detection
        if re.search(CTA_TEXT_RE, text) and len(self.cta_texts) < 4:
            self.cta_texts.append(_tidy(text, 42))
        if self.current["in_nav"] and len(self.nav_labels) < 8 and len(text) < 30:
            if text.lower() not in [n.lower() for n in self.nav_labels]:
                self.nav_labels.append(text)


def _merge_blocks(blocks: list[dict]) -> list[dict]:
    """Fuse the fragments a linear HTML walk produces: a heading block and
    the body that follows it become ONE section; header+nav collapse; empty
    husks (tags with no content) are dropped."""
    out = []
    for b in blocks:
        if not b["heading"] and not b["words"] and not b["imgs"] and not b["form"] \
                and b["tag"] not in ("footer",):
            continue
        if out:
            a = out[-1]
            merge = False
            if a["tag"] == "header" and b["tag"] == "nav":
                merge = True
            elif a["tag"] == "heading" and not b["heading"] and \
                    b["tag"] in ("content", "section", "article", "main", "aside"):
                merge = True
            elif a["tag"] in ("section", "article", "main", "aside") and \
                    not a["heading"] and not b["heading"] and \
                    b["tag"] in ("content", "section", "article"):
                merge = True
            if merge:
                for k in ("words", "imgs", "img_no_alt", "list_items"):
                    a[k] += b[k]
                a["form"] = a["form"] or b["form"]
                a["quote"] = a["quote"] or b["quote"]
                a["tag"] = a["tag"] if a["tag"] != "heading" else "section"
                continue
        out.append(b)
    return out


def _name_block(b: dict, content_index: int) -> str:
    canonical = _classify_heading(b["heading"])
    if b["tag"] in ("header", "nav"):
        return "Menu / navigation"
    if b["tag"] == "footer":
        return "Footer"
    if canonical:
        return canonical
    if b["quote"] and not b["heading"]:
        return "Testimonials"
    if b["form"] and not b["heading"]:
        return "Contact"
    if b["imgs"] >= 4 and b["words"] < 40:
        return "Gallery"
    if content_index == 1:
        return "Hero / welcome"
    if b["heading"]:
        return _tidy(b["heading"], 40) or "Content block"
    return "Content block"


def _dedupe(names: list[str]) -> list[str]:
    out, seen = [], set()
    for n in names:
        key = n.lower()
        if key not in seen:
            out.append(n)
            seen.add(key)
    return out


def analyze(page_html: str) -> dict:
    """Parse and return the homepage structure map. Never raises."""
    empty = {"sections": [], "section_names": [], "nav_labels": [],
             "cta_texts": [], "contact": {}, "socials": [], "platform": "",
             "copyright_year": None, "alt_coverage": None, "lang": "",
             "meta_desc": "", "og": False, "favicon": False, "forms": 0}
    try:
        if not page_html or len(page_html) < 80:
            return empty
        w = _Walk()
        w.feed(page_html[:2_000_000])
        w.close()
        w._flush()
        blocks = _merge_blocks(w.blocks)

        low = page_html.lower()
        platform = ""
        for hint, name in PLATFORM_HINTS:
            if hint in low:
                platform = name
                break
        if not platform and w.generator:
            platform = w.generator
        if not platform and low[:2000].count("gstatic") and "googlesites" in low:
            platform = "Google Sites"

        raw_names = []
        section_list = []
        content_index = 0
        for i, b in enumerate(blocks):
            if b["tag"] == "heading" and not b["heading"]:
                continue
            if b["tag"] not in ("header", "nav", "footer"):
                content_index += 1
            name = _name_block(b, content_index)
            raw_names.append(name)
            note_bits = []
            if b["words"]:
                note_bits.append(f"{b['words']} words")
            if b["imgs"]:
                note_bits.append(f"{b['imgs']} images"
                                 + (f" ({b['img_no_alt']} without alt)" if b["img_no_alt"] else ""))
            if b["quote"]:
                note_bits.append("customer quotes")
            if b["form"]:
                note_bits.append("contact form")
            if b["list_items"] >= 3:
                note_bits.append(f"{b['list_items']}-item list")
            section_list.append({"name": name, "heading": b["heading"],
                                 "note": ", ".join(note_bits)})

        names = _dedupe(raw_names)
        year = None
        m = YEAR_RE.search(w.footer_text)
        if m:
            year = int(m.group(1))
        alt = None
        if w.img_total:
            alt = int(round(100 * w.img_with_alt / w.img_total))
        return {
            "sections": section_list[:12],
            "section_names": names[:12],
            "nav_labels": w.nav_labels,
            "cta_texts": w.cta_texts,
            "contact": {"form": w.forms > 0, "tel": w.tels > 0,
                        "mailto": w.mailtos > 0, "whatsapp": w.whatsapp > 0},
            "socials": sorted(w.socials),
            "platform": platform,
            "copyright_year": year,
            "alt_coverage": alt,
            "lang": w.lang,
            "meta_desc": w.meta_desc,
            "og": w.og, "favicon": w.favicon,
            "forms": w.forms,
        }
    except Exception:  # noqa: BLE001 — a bad page must never break an audit
        return empty


def staleness(year: int | None) -> int:
    """Years since the footer copyright was last updated (0 = current)."""
    if not year:
        return 0
    return max(0, datetime.now(timezone.utc).year - year)
