#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extra real-time AI signal sources (stdlib only, no API key).

Verified reachable from the user's machine on 2026-12-22:
  - Hacker News (Algolia API): AI stories in the last 24h + top comments for hot threads
  - Google News RSS (zh-CN / en-US): AI news in the last day
  - Hugging Face: trending models
  - GitHub search API: newly created repos with many stars (AI-filtered)

Blocked / timing out from this network and therefore not used:
  Reddit, Zhihu hot list, Weibo hot search, Douyin hot list, Baidu, Toutiao.

v6 speed/resilience notes:
  - every request has a short timeout (default 8s) and at most 1 retry, so a flaky
    proxy fails fast instead of stacking 20-25s timeouts;
  - fan-outs go through run_jobs() which enforces a wall-clock deadline and never
    waits for slow stragglers (the pipeline moves on with partial results).
"""
import concurrent.futures
import email.utils
import html
import json
import math
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import events as ev

HERE = Path(__file__).resolve().parent
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
AI_WORDS = re.compile(
    r"(?<![a-z])(ai|llm|llms|agent|agents|agentic|gpt|claude|openai|anthropic|llama|qwen|"
    r"deepseek|kimi|gemini|mistral|diffusion|transformer|rag|mcp|copilot|neural|tts|asr|"
    r"embedding|multimodal|vlm|sora|grok|rag|skill)(?![a-z])|大模型|智能体|人工智能|模型|机器学习",
    re.I,
)
AI_OWNERS = {
    "anthropics", "openai", "google", "deepseek-ai", "qwen", "huggingface", "microsoft",
    "meta-llama", "meta-models", "mistralai", "nvidia", "mozilla", "apple", "bytedance",
    "moonshotai", "xai-org", "cohere", "allenai",
}


def _http(url, timeout=8, retries=1):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(0.8)
    raise last


def run_jobs(jobs, deadline=None, max_workers=16, prefix="src"):
    """Run (name, fn) jobs concurrently with an overall wall-clock deadline.

    Returns (results: dict[name -> value], errors: dict[name -> Exception],
    pending: list[name]). Never raises.

    Why not `with ThreadPoolExecutor(...)`: its __exit__ waits for every worker, so a
    single straggler would still block the caller even after as_completed(timeout=...).
    Here we cancel queued futures and shut down without waiting; every worker is itself
    bounded by short HTTP timeouts, so lingering threads finish within seconds.
    """
    results, errors, pending = {}, {}, []
    jobs = list(jobs or [])
    if not jobs:
        return results, errors, pending
    ex = concurrent.futures.ThreadPoolExecutor(
        max_workers=min(max_workers, len(jobs)), thread_name_prefix=prefix
    )
    try:
        futs = {ex.submit(fn): name for name, fn in jobs}
        done, not_done = concurrent.futures.wait(futs, timeout=deadline)
        for fut in done:
            name = futs[fut]
            try:
                results[name] = fut.result()
            except Exception as exc:  # noqa: BLE001
                errors[name] = exc
        pending = [futs[f] for f in not_done]
        for f in not_done:
            f.cancel()
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return results, errors, pending


def _parse_rfc822(value):
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return " ".join(text.split())


def _hn_comments(story_id, limit=6, per_char=260):
    try:
        data = json.loads(_http(f"https://hn.algolia.com/api/v1/items/{story_id}", timeout=8, retries=0))
    except Exception:
        return []
    out = []
    for child in data.get("children", []) or []:
        txt = _strip_html(child.get("text") or "")
        if txt and len(txt) > 25:
            out.append(txt[:per_char] + ("…" if len(txt) > per_char else ""))
        if len(out) >= limit:
            break
    return out


# -- Hacker News --------------------------------------------------------------

def enrich_event_comments(events, warnings, top_events=3, per_thread=6, deadline=9, max_threads=4):
    """Fetch HN top comments for the top-ranked events.

    Problem this solves: hn_fast stories had no comments at all and fetch_hn only
    commented its top-5 by heat, so fresh alert events often reached the writer with
    zero crowd signal. Without comments the writer cannot judge what people are
    actually arguing about (e.g. "who gets the frontier model first").
    Bounded by deadline; never raises.
    """
    order, by_hid = [], {}
    for e in events[:top_events]:
        for it in e.get("items", []):
            if it.get("top_comments"):
                continue
            hid = None
            m = re.search(r"[?&]id=(\d+)", it.get("hn_url") or "")
            if m:
                hid = m.group(1)
            elif str(it.get("id", "")).startswith("hn-"):
                hid = str(it["id"])[3:]
            if not hid or not hid.isdigit():
                continue
            if hid not in by_hid:
                if len(order) >= max_threads:
                    continue
                order.append(hid)
                by_hid[hid] = []
            by_hid[hid].append(it)
    if not order:
        return 0
    res, errs, pend = run_jobs(
        [(hid, (lambda h=hid: _hn_comments(h, limit=per_thread))) for hid in order],
        deadline=deadline, max_workers=4, prefix="hncomments",
    )
    filled = 0
    for hid in order:
        comments = res.get(hid) or []
        if not comments:
            continue
        for it in by_hid[hid]:
            it["top_comments"] = comments
            filled += 1
    if errs or pend:
        warnings.append(f"事件评论区补充：{len(errs) + len(pend)} 个讨论串超时或失败")
    return filled


def fetch_hn(now, cfg, warnings):
    ex = cfg.get("extra_sources", {})
    since = int(now.timestamp()) - int(ex.get("hn_lookback_hours", 24)) * 3600
    min_points = int(ex.get("hn_min_points", 40))
    queries = ex.get("hn_queries") or ["AI", "LLM", "OpenAI", "Anthropic", "Claude", "GPT"]
    seen, items = {}, []

    def one(q):
        url = (
            "https://hn.algolia.com/api/v1/search?"
            + urllib.parse.urlencode({
                "query": q,
                "tags": "story",
                "numericFilters": f"created_at_i>{since},points>{min_points}",
                "hitsPerPage": 25,
            })
        )
        return json.loads(_http(url, timeout=8))

    res, errs, pend = run_jobs([(q, (lambda q=q: one(q))) for q in queries], deadline=12, max_workers=6)
    for q in queries:
        if q in pend:
            warnings.append(f"HN 查询 {q} 超时跳过")
            continue
        if q in errs:
            warnings.append(f"HN 查询 {q} 失败：{type(errs[q]).__name__}")
            continue
        data = res.get(q) or {}
        for hit in data.get("hits", []):
            oid = str(hit.get("objectID"))
            if oid in seen:
                continue
            title = hit.get("title") or ""
            if not title:
                continue
            seen[oid] = True
            text = (title + " " + (hit.get("story_text") or "")).strip()
            ct, _ = ev.text_controversy(text, base=0.08, step=0.10)
            ct = max(ct, ev.hn_controversy(hit.get("points"), hit.get("num_comments"), text))
            items.append({
                "id": f"hn-{oid}",
                "platform": "Hacker News",
                "source": "Hacker News",
                "kind": "hn",
                "hn_id": oid,
                "title": title,
                "text": text[:400],
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={oid}",
                "hn_url": f"https://news.ycombinator.com/item?id={oid}",
                "author": hit.get("author"),
                "publishedAt": datetime.fromtimestamp(hit.get("created_at_i", since), tz=timezone.utc).isoformat(),
                "heat": ev.norm_hn_heat(hit.get("points"), hit.get("num_comments")),
                "controversy": ct,
                "engagement": {"points": hit.get("points", 0), "comments": hit.get("num_comments", 0)},
                "top_comments": [],
                "tags": [],
            })

    # enrich the hottest threads with a few top comments
    top = sorted(items, key=lambda x: x["heat"], reverse=True)[: int(ex.get("hn_comments_for", 5))]
    if top:
        res2, _, _ = run_jobs(
            [(str(it["hn_id"]), (lambda i=it["hn_id"]: _hn_comments(i))) for it in top],
            deadline=8, max_workers=6,
        )
        for it in top:
            it["top_comments"] = res2.get(str(it["hn_id"])) or []
    items.sort(key=lambda x: x["heat"], reverse=True)
    return items


# -- Google News RSS ----------------------------------------------------------

def fetch_gnews(lang, now, cfg, warnings):
    max_items = int(cfg.get("extra_sources", {}).get("gnews_max_items", 40))
    if lang == "zh":
        query = "AI OR 人工智能 OR 大模型 OR OpenAI OR Claude when:1d"
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
        )
        platform, source_default = "Google News(zh)", "Google News 中文"
    else:
        query = "AI OR OpenAI OR Anthropic OR Claude when:1d"
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        )
        platform, source_default = "Google News(en)", "Google News"
    root = ET.fromstring(_http(url, timeout=8))
    items, seen_titles = [], set()
    for node in root.findall(".//item"):
        title = (node.findtext("title") or "").strip()
        if not title:
            continue
        key = re.sub(r"\W+", "", title.lower())[:60]
        if key in seen_titles:
            continue
        seen_titles.add(key)
        pub = _parse_rfc822(node.findtext("pubDate") or "")
        if pub is not None and (now - pub).total_seconds() > 36 * 3600:
            continue
        age_h = (now - pub).total_seconds() / 3600.0 if pub else 12.0
        src_el = node.find("source")
        outlet = (src_el.text.strip() if src_el is not None and src_el.text else "") or _guess_outlet(title) or source_default
        clean_title = re.sub(r"\s+-\s+[^-]{2,30}$", "", title).strip() if " - " in title else title
        ct, _ = ev.text_controversy(title, base=0.08, step=0.15)
        items.append({
            "id": f"gn-{lang}-{abs(hash(key)) % 10**10}",
            "platform": platform,
            "source": f"{source_default} · {outlet}",
            "outlet": outlet,
            "kind": "news",
            "title": clean_title,
            "text": clean_title,
            "url": node.findtext("link") or "",
            "author": outlet,
            "publishedAt": (pub or now).isoformat(),
            "heat": ev.norm_news_heat(age_h, clean_title),
            "controversy": ct,
            "engagement": {},
            "top_comments": [],
            "tags": [],
        })
        if len(items) >= max_items:
            break
    return items


def _guess_outlet(title):
    if " - " in title:
        tail = title.rsplit(" - ", 1)[-1].strip()
        if 1 < len(tail) <= 30:
            return tail
    return ""


# -- Hugging Face -------------------------------------------------------------

def fetch_hf(now, cfg, warnings):
    data = json.loads(
        _http("https://huggingface.co/api/models?sort=trendingScore&limit=12&direction=-1", timeout=8)
    )
    items = []
    for m in data[:12]:
        mid = m.get("id") or ""
        if not mid:
            continue
        likes = int(m.get("likes") or 0)
        text = (
            f"模型 {mid}，likes {likes}，下载 {m.get('downloads', 0)}，"
            f"创建于 {str(m.get('createdAt', ''))[:10]}"
        )
        items.append({
            "id": f"hf-{mid}",
            "platform": "HuggingFace",
            "source": "HuggingFace Trending",
            "kind": "model",
            "title": f"HF 趋势模型：{mid}（{likes} 赞）",
            "text": text,
            "url": f"https://huggingface.co/{mid}",
            "author": mid.split("/")[0],
            "publishedAt": m.get("createdAt"),
            "heat": ev.norm_hf_heat(likes),
            "controversy": 0.10,
            "engagement": {"likes": likes, "downloads": m.get("downloads", 0)},
            "top_comments": [],
            "tags": [],
        })
    return items


# -- GitHub new hot repos -----------------------------------------------------

def fetch_github(now, cfg, warnings):
    since = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    q = urllib.parse.quote(f"created:>{since} stars:>150")
    data = json.loads(
        _http(
            f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page=30",
            timeout=8,
        )
    )
    items = []
    for r in data.get("items", []):
        full = r.get("full_name") or ""
        desc = r.get("description") or ""
        topics = " ".join(r.get("topics") or [])
        blob = f"{full} {desc} {topics}"
        owner = full.split("/")[0].lower()
        if not (AI_WORDS.search(blob) or owner in AI_OWNERS):
            continue
        stars = int(r.get("stargazers_count") or 0)
        text = f"{full} 获 {stars} 星，{r.get('language') or '未知语言'}，创建于 {str(r.get('created_at', ''))[:10]}。简介：{desc or '（无）'}"
        items.append({
            "id": f"gh-{full}",
            "platform": "GitHub",
            "source": "GitHub 新晋热门仓库",
            "kind": "repo",
            "title": f"GitHub 新项目 {full}：{stars} 星",
            "text": text,
            "url": r.get("html_url"),
            "author": full.split("/")[0],
            "publishedAt": r.get("created_at"),
            "heat": ev.norm_gh_heat(stars),
            "controversy": 0.12,
            "engagement": {"stars": stars, "forks": r.get("forks_count", 0)},
            "top_comments": [],
            "tags": [],
        })
        if len(items) >= 10:
            break
    return items


# -- orchestration ------------------------------------------------------------

# -- Chinese hot boards: one generic fetcher, 5 platforms -------------------------
AI_HOT_KEYWORDS = (
    "ai", "人工智能", "大模型", "模型", "gpt", "openai", "claude", "anthropic", "deepseek", "kimi",
    "qwen", "千问", "豆包", "元宝", "智能体", "agent", "算力", "芯片", "英伟达", "nvidia", "马斯克",
    "grok", "gemini", "机器人", "openai",
)
TECH_HOT_KEYWORDS = (
    "科技", "芯片", "半导体", "光刻", "台积电", "英伟达", "nvidia", "amd", "高通", "英特尔", "intel",
    "手机", "苹果", "iphone", "华为", "鸿蒙", "麒麟", "小米", "荣耀", "oppo", "vivo", "折叠屏",
    "汽车", "新能源", "电动车", "特斯拉", "tesla", "马斯克", "spacex", "星舰", "starship", "火箭",
    "航天", "卫星", "星链", "starlink", "比亚迪", "蔚来", "小鹏", "理想", "问界", "su7", "yu7",
    "电池", "固态电池", "储能", "光伏", "充电", "自动驾驶", "智驾", "机器人", "人形机器人", "具身智能",
    "无人机", "大疆", "京东", "刘强东", "追觅", "阿里", "腾讯", "字节", "美团", "拼多多", "百度",
    "网易", "蚂蚁", "微软", "谷歌", "meta", "亚马逊", "索尼", "三星", "面板", "oled", "显示",
    "5g", "6g", "算力", "数据中心", "服务器", "量子", "通信", "卫星导航", "数据安全", "数字货币",
    "出口管制", "制裁", "关税", "反垄断", "收购", "并购", "裁员", "上市", "极氪", "领克",
)


def _kw_hit(text, kws):
    low = (text or "").lower()
    return [k for k in kws if k and k.lower() in low]


def _board_rows(kind, data, spec):
    """Return [(title, hot_value, url, text, tags)] from a platform payload."""
    rows = []
    if kind == "douyin":
        for it in ((data.get("data") or {}).get("word_list") or []):
            w = it.get("word") or ""
            rows.append((w, it.get("hot_value") or 0, "https://www.douyin.com/search/" + urllib.parse.quote(w), w, []))
    elif kind == "toutiao":
        for it in (data.get("data") or []):
            rows.append((it.get("Title") or "", it.get("HotValue") or 0, (it.get("Url") or "").split("?")[0], it.get("Title") or "", []))
    elif kind == "baidu":
        try:
            lst = data["data"]["cards"][0]["content"][0]["content"]
        except Exception:
            lst = []
        for i, it in enumerate(lst):
            w = it.get("word") or ""
            rows.append((w, len(lst) - i, it.get("url") or "", w, []))
    elif kind == "tieba":
        for it in (((data.get("data") or {}).get("bang_topic") or {}).get("topic_list") or []):
            t = it.get("topic_name") or ""
            d = it.get("topic_desc") or ""
            rows.append((t, it.get("discuss_num") or 0, it.get("topic_url") or "", (t + "。" + d).strip("。"), []))
    elif kind == "ths":
        keep = spec.get("keep_names") or []
        for it in ((data.get("data") or {}).get("stock_list") or []):
            name = str(it.get("name") or "")
            cat = str(it.get("analyse_title") or "").strip()
            if not cat and not any(k and k in name for k in keep):
                continue  # most rows are pure ticker hype with no event behind them
            tags = [str(c) for c in ((it.get("tag") or {}).get("concept_tag") or [])][:5]
            summary = cat or "、".join(tags)
            analyse = " ".join(str(it.get("analyse") or "").split())
            title = f"{name}：{summary}"
            text = (summary + "。" + analyse)[:400] if analyse else summary
            rows.append((title, float(it.get("rate") or 0), f"https://stockpage.10jqka.com.cn/{it.get('code')}/", text, tags))
    return rows


def _board_get(spec):
    """Some boards reject the short bot UA; use a browser UA + referer."""
    import gzip
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
         "Accept": "*/*", "Referer": spec.get("referer") or "https://www.baidu.com/"}
    last = None
    for _ in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(spec["url"], headers=h), timeout=10) as resp:
                raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last


def fetch_hot_board(spec, now, cfg, warnings):
    """Generic Chinese hot-board fetcher (config: extra_sources.hot_boards)."""
    ex = cfg.get("extra_sources", {})
    kws = [str(k).lower() for k in (spec.get("keywords") or ex.get("hot_keywords") or [])]
    data = json.loads(_board_get(spec))
    rows = _board_rows(spec["kind"], data, spec)
    if kws:
        hit = [r for r in rows if _kw_hit(r[0] + " " + r[3] + " " + " ".join(r[4]), kws)]
        rows = hit or rows[: min(6, len(rows))]  # never empty when the board had data
    rows = rows[: int(spec.get("max_items", 12))]
    max_hot = max([float(r[1] or 0) for r in rows] or [1.0]) or 1.0
    items = []
    for title, hot, url, text, tags in rows:
        title = " ".join(str(title).split())[:160]
        if not title:
            continue
        heat = round(56.0 + 42.0 * math.sqrt(max(0.0, min(1.0, float(hot or 0) / max_hot))), 1)
        ct, _ = ev.text_controversy(title + " " + text[:140] + " " + " ".join(tags), base=0.08, step=0.14)
        items.append({
            "id": f"board-{spec['kind']}-{abs(hash(title)) % 10**10}",
            "platform": spec.get("platform", spec["name"]), "source": spec["name"], "kind": "hotlist",
            "title": title, "text": text[:400], "url": url, "author": spec["name"],
            "publishedAt": now.isoformat(), "heat": heat, "controversy": ct,
            "engagement": {"hot": hot}, "top_comments": [], "tags": (tags or [])[:5],
        })
    return items


def collect_extra(cfg, now=None, warnings=None):
    """Return (items, status, warnings). Never raises."""
    now = now or datetime.now(timezone.utc)
    warnings = warnings if warnings is not None else []
    ex = cfg.get("extra_sources", {})
    if not ex.get("enabled", True):
        return [], {"enabled": False}, warnings
    deadline = float(cfg.get("runtime", {}).get("stage_deadline_s", 40))
    jobs = []
    if ex.get("hn", True):
        jobs.append(("hn", lambda: fetch_hn(now, cfg, warnings)))
    if ex.get("gnews_zh", True):
        jobs.append(("gnews_zh", lambda: fetch_gnews("zh", now, cfg, warnings)))
    if ex.get("gnews_en", True):
        jobs.append(("gnews_en", lambda: fetch_gnews("en", now, cfg, warnings)))
    if ex.get("huggingface", True):
        jobs.append(("huggingface", lambda: fetch_hf(now, cfg, warnings)))
    if ex.get("github", True):
        jobs.append(("github", lambda: fetch_github(now, cfg, warnings)))
    for spec in ex.get("hot_boards") or []:
        jobs.append(("board:" + spec["name"], (lambda sp=spec: fetch_hot_board(sp, now, cfg, warnings))))

    res, errs, pend = run_jobs(jobs, deadline=deadline, max_workers=6, prefix="extra")
    items, status = [], {}
    for name, _ in jobs:
        if name in res:
            got = res[name] or []
            items.extend(got)
            status[name] = {"ok": True, "count": len(got)}
        elif name in errs:
            exc = errs[name]
            status[name] = {"ok": False, "count": 0, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
            warnings.append(f"扩展源 {name} 拉取失败：{type(exc).__name__}: {str(exc)[:80]}")
        else:
            status[name] = {"ok": False, "count": 0, "error": f"timeout>{deadline:.0f}s"}
            warnings.append(f"扩展源 {name} 超过 {deadline:.0f}s 预算，已跳过")
    return items, status, warnings
