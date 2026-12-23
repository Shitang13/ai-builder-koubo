#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch article body text for the hottest eligible items (bounded, best-effort)."""
import gzip, html as html_lib, re, urllib.request
from datetime import datetime, timezone
from sources import UA, run_jobs

DATE_IN_TEXT = re.compile(r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(20\d\d)\b")
DATE_IN_URL = re.compile(r"/(20\d\d)/(\d{1,2})/(\d{1,2})/")
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
SKIP_HOSTS = ("news.google.com", "youtube.com", "youtu.be", "news.ycombinator.com", "twitter.com", "x.com")
ELIGIBLE_KINDS = ("firstparty", "blogger", "media", "blog", "hn")


def fetch_html(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*", "Accept-Encoding": "gzip, identity"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode("utf-8", "ignore")


def strip_tags(text):
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def extract_main_text(html_text, limit=1500):
    h = re.sub(r"<(script|style|noscript|svg|template|nav|footer|header)[^>]*>.*?</\1>", " ", html_text or "", flags=re.S | re.I)
    seg = h
    for pat in (r"<article[^>]*>(.*?)</article>", r"<main[^>]*>(.*?)</main>", r"<body[^>]*>(.*?)</body>"):
        m = re.search(pat, h, re.S | re.I)
        if m and len(m.group(1)) > 400:
            seg = m.group(1)
            break
    texts = [t for t in (strip_tags(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", seg, re.S | re.I)) if len(t) >= 30]
    return " ".join(texts)[:limit] if texts else strip_tags(seg)[:limit]


def _dt(s):
    try:
        d = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def extract_date(html_text, text, url=""):
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html_text or "")
    if m and (d := _dt(m.group(1))):
        return d
    for chunk in ((text or "")[:600], strip_tags((html_text or "")[:20000])[:600]):
        m = DATE_IN_TEXT.search(chunk)
        if m and (mon := MONTHS.get(m.group(1)[:3].lower())):
            try:
                return datetime(int(m.group(3)), mon, int(m.group(2)), tzinfo=timezone.utc)
            except Exception:
                pass
    m = re.search(r'<time[^>]+datetime="([^"]+)"', html_text or "")
    if m and (d := _dt(m.group(1))):
        return d
    m = DATE_IN_URL.search(url or "")
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def extract_title(html_text):
    for pat in (r"<h1[^>]*>(.*?)</h1>", r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', r"<title[^>]*>(.*?)</title>"):
        m = re.search(pat, html_text or "", re.S | re.I)
        if m and (t := strip_tags(m.group(1))):
            return t[:180]
    return ""


def _eligible(it):
    url = it.get("url") or ""
    return (url.startswith("http") and not any(h in url for h in SKIP_HOSTS)
            and it.get("kind") in ELIGIBLE_KINDS)


def enrich_items(items, now=None, warnings=None, limit=6, per_item_chars=1400, deadline=18):
    """Attach `fulltext` (and missing publishedAt) to the hottest eligible items."""
    seen, cands = set(), []
    for it in sorted(items, key=lambda x: (0 if x.get("kind") in ("firstparty", "blogger") else 1, -x.get("heat", 0))):
        if len(cands) >= limit:
            break
        key = (it.get("url") or "").rstrip("/").lower()
        if it.get("fulltext") or not _eligible(it) or key in seen:
            continue
        seen.add(key)
        cands.append(it)
    if not cands:
        return 0

    def work(it):
        html_text = fetch_html(it["url"], timeout=8)
        text = extract_main_text(html_text, per_item_chars)
        return text, extract_date(html_text, text, it["url"])

    res, _errs, _pend = run_jobs([(str(i), (lambda it=it: work(it))) for i, it in enumerate(cands)],
                                 deadline=deadline, max_workers=6, prefix="enrich")
    ok = 0
    for i, it in enumerate(cands):
        got = res.get(str(i))
        if not got:
            continue
        text, date = got
        if text and len(text) > 120:
            it["fulltext"] = text
            ok += 1
        if date is not None and not it.get("publishedAt"):
            it["publishedAt"] = date.isoformat()
    return ok
