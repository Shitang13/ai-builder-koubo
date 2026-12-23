#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""First-party & VIP watch radar (stdlib only, no credentials).

Why: general aggregators lag. This module watches first-hand sources directly:
  - Official blogs/feeds via RSS/Atom: OpenAI, Google DeepMind, Google AI, NVIDIA,
    HuggingFace, The Verge AI, WIRED AI, MIT Tech Review AI, The Information,
    Simon Willison (知名 AI 博主), Latent Space, Import AI
  - Anthropic news page (no RSS; HTML scrape, article pages cached across cycles)
  - YouTube channel feeds (Lex Fridman, Y Combinator, DeepMind) for new VIP videos
  - Google News VIP queries (Musk / Altman / Amodei / Nvidia / researchers / 中文快讯)
  - Hacker News search_by_date last 8h (fast-rising threads)
Direct X/Twitter timelines are NOT required: X statements are caught via Google News VIP
radar and the follow-builders feed. An optional X module exists but is disabled by default.

v6 speed/resilience notes:
  - short per-request timeouts (8s) + 1 retry; fan-outs go through run_jobs() with an
    overall deadline so one slow host cannot stall the rest;
  - Anthropic article pages are cached in <out>/.cache/shared/anthropic_pages.json,
    so a cycle usually only fetches the list page (1 request) instead of 8 articles;
"""
import concurrent.futures
import gzip
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import events as ev
from sources import UA, _parse_rfc822, _strip_html, run_jobs

ANTHROPIC_SKIP = {
    "announcements", "policy", "features", "safeguards", "security", "research",
    "category", "legal", "product", "societal-impacts", "alignment", "interpretability",
    "news",
}


def _http(url, timeout=8, retries=1):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip, identity"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
                if "gzip" in enc or raw[:2] == b"\x1f\x8b":
                    try:
                        raw = gzip.decompress(raw)
                    except Exception:
                        pass
                return raw
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(0.8)
    raise last


def _local(tag):
    return tag.rsplit("}", 1)[-1].split(":")[-1].lower()


def _parse_date(value):
    if not value:
        return None
    value = value.strip()
    dt = _parse_rfc822(value)
    if dt is not None:
        return dt
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _load_json_file(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _atomic_write_json(path, data):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = f"{path}.tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


# -- generic RSS / Atom feed --------------------------------------------------

def parse_feed(raw, feed_cfg, now, warnings):
    name = feed_cfg["name"]
    platform = feed_cfg.get("platform", name)
    kind = feed_cfg.get("kind", "media")
    heat_base = float(feed_cfg.get("heat_base", 62))
    lookback = float(feed_cfg.get("lookback_hours", 36))
    vip = bool(feed_cfg.get("vip", False))
    text = raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else raw
    try:
        root = ET.fromstring(text.lstrip("\ufeff \n\r\t"))
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"feed {name} 解析失败：{type(exc).__name__}")
        return []
    entries = [el for el in root.iter() if _local(el.tag) in ("item", "entry")]
    items = []
    for el in entries[:40]:
        fields = {}
        for ch in el:
            key = _local(ch.tag)
            if key == "link":
                href = ch.get("href")
                rel = ch.get("rel") or "alternate"
                if href and (rel == "alternate" or "link" not in fields):
                    fields["link"] = href
                elif not href and (ch.text or "").strip():
                    fields.setdefault("link", ch.text.strip())
            elif key in ("title", "description", "summary", "content", "published", "updated", "pubdate"):
                val = "".join(ch.itertext()).strip() if len(list(ch)) else (ch.text or "").strip()
                if key == "pubdate":
                    key = "published"
                if key == "updated" and "published" in fields:
                    continue
                if key not in fields or (key == "published" and fields.get(key) is None):
                    fields[key] = val
        title = _strip_html(fields.get("title", ""))
        link = (fields.get("link") or "").strip()
        if not title or not link:
            continue
        pub = _parse_date(fields.get("published") or fields.get("updated"))
        age_h = (now - pub).total_seconds() / 3600.0 if pub else 8.0
        if age_h > lookback or age_h < -2:
            continue
        summary = _strip_html(fields.get("description") or fields.get("summary") or fields.get("content") or "")[:280]
        blob = f"{title} {summary}"
        ct, _ = ev.text_controversy(blob, base=0.08, step=0.14)
        items.append({
            "id": f"feed-{abs(hash(name + link)) % 10**12}",
            "platform": platform,
            "source": name,
            "kind": kind,
            "title": title,
            "text": (title + "。" + summary).strip("。")[:420],
            "url": link,
            "author": name,
            "publishedAt": (pub or now).isoformat(),
            "heat": ev.feed_heat(heat_base, age_h, ct),
            "controversy": ct,
            "engagement": {},
            "top_comments": [],
            "tags": [],
            "vip": vip,
        })
    return items


# -- Anthropic news HTML (with page cache) ------------------------------------

def _anthropic_item(slug, url, text, pub, title, now, lookback):
    age_h = (now - pub).total_seconds() / 3600.0
    if age_h > lookback or age_h < -2:
        return None
    title = (title or slug.replace("-", " ").title())[:160]
    ct, _ = ev.text_controversy(title, base=0.08, step=0.14)
    return {
        "id": f"anthropic-{slug}",
        "platform": "Anthropic 官网",
        "source": "Anthropic 官网",
        "kind": "firstparty",
        "title": title,
        "text": (title + "。" + text[:280]).strip("。")[:420],
        "fulltext": text,
        "url": url,
        "author": "Anthropic",
        "publishedAt": pub.isoformat(),
        "heat": ev.feed_heat(86, max(0.0, age_h), ct),
        "controversy": ct,
        "engagement": {},
        "top_comments": [],
        "tags": [],
        "vip": True,
    }


def fetch_anthropic(now, cfg, warnings, cache_path=None):
    """Anthropic has no RSS. Scan /news for slugs, then read each article's real
    date/title/first paragraphs (list-page <time> tokens are unreliable).

    Article pages are cached in `cache_path` (JSON) so repeated 10-min cycles only
    hit the list page; cached entries older than the lookback are skipped outright.
    """
    import articles as art

    w = cfg.get("watch", {})
    lookback = float(w.get("anthropic_lookback_hours", 48))
    cache_hours = float(cfg.get("runtime", {}).get("anthropic_cache_hours", 6))
    try:
        page = _http("https://www.anthropic.com/news", timeout=8).decode("utf-8", "ignore")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Anthropic news fetch failed: {type(exc).__name__}")
    slugs, titles = [], {}
    for _full, slug, inner in re.findall(r'<a[^>]+href="(/news/([a-z0-9\-]+))"[^>]*>(.*?)</a>', page, re.S):
        txt = " ".join(_strip_html(inner).split())
        if txt and slug not in titles:
            titles[slug] = txt[:160]
        if slug in ANTHROPIC_SKIP or slug in slugs:
            continue
        slugs.append(slug)
        if len(slugs) >= 5:
            break

    cache = _load_json_file(cache_path, {"pages": {}}) if cache_path else {"pages": {}}
    pages = cache.get("pages") if isinstance(cache, dict) else {}
    if not isinstance(pages, dict):
        pages = {}
    now_ts = now.timestamp()
    due = []
    cached_items = []
    for slug in slugs:
        url = f"https://www.anthropic.com/news/{slug}"
        entry = pages.get(slug) or {}
        pub = _parse_date(entry.get("date") or "")
        if entry and pub is not None:
            age_h = (now - pub).total_seconds() / 3600.0
            if age_h > lookback:
                continue  # already outside window: no need to refetch
            fresh = (now_ts - float(entry.get("fetchedAt") or 0)) <= cache_hours * 3600
            if fresh and entry.get("text"):
                it = _anthropic_item(slug, entry.get("url") or url, entry.get("text") or "",
                                     pub, entry.get("title") or titles.get(slug), now, lookback)
                if it:
                    cached_items.append(it)
                continue
        due.append(slug)

    def work(slug):
        url = f"https://www.anthropic.com/news/{slug}"
        h = _http(url, timeout=8).decode("utf-8", "ignore")
        text = art.extract_main_text(h, 1300)
        date = art.extract_date(h, text, url)
        h1 = art.extract_title(h)
        return slug, url, text, date, (h1 or titles.get(slug) or "")

    items = list(cached_items)
    if due:
        res, errs, pend = run_jobs(
            [(slug, (lambda s=slug: work(s))) for slug in due], deadline=20, max_workers=5, prefix="anth"
        )
        for slug in due:
            if slug in res:
                _slug, url, text, pub, title = res[slug]
                if pub is None:
                    continue
                pages[slug] = {
                    "url": url, "text": text, "date": pub.isoformat(), "title": title,
                    "fetchedAt": now_ts,
                }
                it = _anthropic_item(slug, url, text, pub, title, now, lookback)
                if it:
                    items.append(it)
            elif slug in errs:
                warnings.append(f"Anthropic 文章 {slug} 拉取失败：{type(errs[slug]).__name__}")
            else:
                warnings.append(f"Anthropic 文章 {slug} 超时跳过")

    if cache_path:
        # prune entries older than 7 days by fetchedAt and persist atomically
        pages = {
            k: v for k, v in pages.items()
            if now_ts - float((v or {}).get("fetchedAt") or 0) <= 7 * 86400
        }
        _atomic_write_json(cache_path, {"pages": pages})

    items.sort(key=lambda x: x["publishedAt"], reverse=True)
    return items[:6]


# -- YouTube channel feeds ----------------------------------------------------

def fetch_youtube(now, cfg, warnings):
    w = cfg.get("watch", {})
    lookback = float(w.get("youtube_lookback_hours", 36))
    channels = w.get("youtube_channels", [])
    items = []

    def one(ch):
        url = f"https://www.youtube.com/feeds/videos.xml?channel_id={ch['channel_id']}"
        return _http(url, timeout=8)

    res, errs, pend = run_jobs(
        [(ch["name"], (lambda ch=ch: one(ch))) for ch in channels], deadline=15, max_workers=4, prefix="yt"
    )
    for ch in channels:
        name = ch["name"]
        if name in errs:
            warnings.append(f"YouTube {name} 拉取失败：{type(errs[name]).__name__}")
            continue
        if name not in res:
            warnings.append(f"YouTube {name} 超时跳过")
            continue
        raw = res[name]
        try:
            root = ET.fromstring(raw.decode("utf-8", "ignore"))
        except Exception:
            warnings.append(f"YouTube {name} 解析失败")
            continue
        for entry in [e for e in root.iter() if _local(e.tag) == "entry"][:8]:
            title, link, pub = "", "", None
            for child in entry:
                k = _local(child.tag)
                if k == "title":
                    title = (child.text or "").strip()
                elif k == "link" and child.get("rel") == "alternate":
                    link = child.get("href") or ""
                elif k == "published":
                    pub = _parse_date(child.text)
            if not title or not link:
                continue
            age_h = (now - pub).total_seconds() / 3600.0 if pub else 12.0
            if age_h > lookback:
                continue
            ct, _ = ev.text_controversy(title, base=0.08, step=0.14)
            items.append({
                "id": f"yt-{link}",
                "platform": "YouTube",
                "source": f"YouTube · {ch['name']}",
                "kind": "video",
                "title": title,
                "text": f"{ch['name']} 新视频：{title}",
                "url": link,
                "author": ch["name"],
                "publishedAt": (pub or now).isoformat(),
                "heat": ev.feed_heat(66 if ch.get("vip", True) else 60, age_h, ct),
                "controversy": ct,
                "engagement": {},
                "top_comments": [],
                "tags": [],
                "vip": bool(ch.get("vip", True)),
            })
    return items


# -- Google News VIP queries (when:6h) ---------------------------------------

def fetch_vip_news(now, cfg, warnings):
    w = cfg.get("watch", {})
    queries = w.get("vip_queries", [])
    names = w.get("vip_names", [])
    items, seen = [], set()

    def one(q):
        lang = q.get("lang", "en")
        if lang == "zh":
            params = {"q": q["q"], "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
        else:
            params = {"q": q["q"], "hl": "en-US", "gl": "US", "ceid": "US:en"}
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
        return _http(url, timeout=8)

    res, errs, pend = run_jobs(
        [(str(i), (lambda q=q: one(q))) for i, q in enumerate(queries)], deadline=15, max_workers=6, prefix="vip"
    )
    for idx, q in enumerate(queries):
        key_i = str(idx)
        if key_i in errs:
            warnings.append(f"VIP 雷达「{q.get('group')}」拉取失败：{type(errs[key_i]).__name__}")
            continue
        if key_i not in res:
            warnings.append(f"VIP 雷达「{q.get('group')}」超时跳过")
            continue
        try:
            root = ET.fromstring(res[key_i])
        except Exception:
            warnings.append(f"VIP 雷达「{q.get('group')}」解析失败")
            continue
        max_age = float(q.get("max_age_hours", 8))
        full = False
        for node in root.findall(".//item"):
            title = (node.findtext("title") or "").strip()
            if not title:
                continue
            key = re.sub(r"\W+", "", title.lower())[:60]
            if key in seen:
                continue
            pub = _parse_rfc822(node.findtext("pubDate") or "")
            age_h = (now - pub).total_seconds() / 3600.0 if pub else 6.0
            if age_h > max_age or age_h < -1:
                continue
            seen.add(key)
            src_el = node.find("source")
            outlet = (src_el.text.strip() if src_el is not None and src_el.text else "") or "Google News"
            clean = re.sub(r"\s+-\s+[^-]{2,32}$", "", title).strip()
            matched = [n for n in names if n.lower() in clean.lower()]
            ct, _ = ev.text_controversy(clean, base=0.08, step=0.16)
            items.append({
                "id": f"vip-{abs(hash(key)) % 10**12}",
                "platform": "Google News(VIP雷达)",
                "source": f"VIP雷达 · {outlet}",
                "kind": "vip_news",
                "title": clean,
                "text": clean,
                "url": node.findtext("link") or "",
                "author": outlet,
                "publishedAt": (pub or now).isoformat(),
                "heat": ev.feed_heat(70 if matched else 62, age_h, ct),
                "controversy": ct,
                "engagement": {},
                "top_comments": [],
                "tags": [],
                "vip": True,
                "vip_match": matched[:3],
                "vip_group": q.get("group"),
            })
            if len(items) >= 60:
                full = True
                break
        if full:
            break
    return items


# -- Hacker News fast-rising (last 8h) ---------------------------------------

def fetch_hn_fast(now, cfg, warnings):
    since = int(now.timestamp()) - 8 * 3600
    queries = ["Musk", "Altman", "Amodei", "OpenAI", "Anthropic", "Claude", "AI"]
    items, seen = [], set()

    def one(q):
        url = "https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode({
            "query": q, "tags": "story", "numericFilters": f"created_at_i>{since},points>18", "hitsPerPage": 15,
        })
        return json.loads(_http(url, timeout=8))

    res, errs, pend = run_jobs(
        [(q, (lambda q=q: one(q))) for q in queries], deadline=15, max_workers=7, prefix="hnfast"
    )
    if errs:
        warnings.append(f"HN 快讯查询失败：{type(next(iter(errs.values()))).__name__}")
    for q in queries:
        if q not in res or not res[q]:
            continue
        for hit in (res[q] or {}).get("hits", []):
            oid = str(hit.get("objectID"))
            if oid in seen or not hit.get("title"):
                continue
            seen.add(oid)
            title = hit["title"]
            ct = max(
                ev.text_controversy(title, base=0.08, step=0.10)[0],
                ev.hn_controversy(hit.get("points"), hit.get("num_comments"), title),
            )
            items.append({
                "id": f"hn-{oid}",
                "platform": "Hacker News",
                "source": "Hacker News",
                "kind": "hn",
                "title": title,
                "text": title,
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={oid}",
                "author": hit.get("author"),
                "publishedAt": datetime.fromtimestamp(hit.get("created_at_i", since), tz=timezone.utc).isoformat(),
                "heat": ev.norm_hn_heat(hit.get("points"), hit.get("num_comments")),
                "controversy": ct,
                "engagement": {"points": hit.get("points", 0), "comments": hit.get("num_comments", 0)},
                "top_comments": [],
                "tags": [],
            })
    return items


# -- orchestration ------------------------------------------------------------

def build_watch_jobs(cfg, now, warnings, cache_path=None):
    """Return (jobs, labels) for the watch stage. Pure (no network), testable."""
    w = cfg.get("watch", {})
    jobs = []
    for feed in w.get("feeds", []):
        jobs.append((
            f"feed:{feed['name']}",
            lambda f=feed: parse_feed(_http(f["url"], timeout=8), f, now, warnings),
        ))
    if w.get("anthropic_news", True):
        jobs.append(("anthropic", lambda: fetch_anthropic(now, cfg, warnings, cache_path=cache_path)))
    if w.get("youtube", True):
        jobs.append(("youtube", lambda: fetch_youtube(now, cfg, warnings)))
    if w.get("vip_news", True):
        jobs.append(("vip_news", lambda: fetch_vip_news(now, cfg, warnings)))
    if w.get("hn_fast", True):
        jobs.append(("hn_fast", lambda: fetch_hn_fast(now, cfg, warnings)))
    return jobs


def collect_watch(cfg, now=None, warnings=None, cache_path=None):
    """Return (items, status, warnings). Never raises."""
    now = now or datetime.now(timezone.utc)
    warnings = warnings if warnings is not None else []
    w = cfg.get("watch", {})
    if not w.get("enabled", True):
        return [], {"enabled": False}, warnings
    jobs = build_watch_jobs(cfg, now, warnings, cache_path=cache_path)
    deadline = float(cfg.get("runtime", {}).get("stage_deadline_s", 40))
    res, errs, pend = run_jobs(jobs, deadline=deadline, max_workers=16, prefix="watch")

    items, status = [], {}
    for name, _ in jobs:
        if name in errs:
            exc = errs[name]
            status[name] = {"ok": False, "count": 0, "error": f"{type(exc).__name__}: {str(exc)[:100]}"}
            warnings.append(f"一手源 {name} 拉取失败：{type(exc).__name__}: {str(exc)[:70]}")
            continue
        if name not in res:
            status[name] = {"ok": False, "count": 0, "error": f"timeout>{deadline:.0f}s"}
            warnings.append(f"一手源 {name} 超过 {deadline:.0f}s 预算，已跳过")
            continue
        got = res[name] or []
        items.extend(got)
        status[name] = {"ok": True, "count": len(got)}
    return items, status, warnings
