#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch follow-builders central feeds and write a normalized brief.json.

Stdlib only / no API key. If the network fails, falls back to the newest local
cache under <out-dir>/.cache/ and records a warning.

v6 speed/resilience notes:
  - the 3 follow-builders feeds are fetched in parallel with a short TTL cache
    (runtime.feed_cache_minutes, default 20) so a 10-min loop does not re-download
    unchanged JSON every cycle;
  - follow-builders, watch radar and extra hot sources run in ONE concurrent stage
    (wall time = slowest stage, not sum of stages);
  - each stage has a deadline; missing stages degrade gracefully with warnings.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor  # noqa: F401  (kept for API compat)
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import events as ev  # noqa: E402
from sources import collect_extra, enrich_event_comments, run_jobs  # noqa: E402
from watch import collect_watch  # noqa: E402
import articles as art  # noqa: E402

SKILL_DIR = HERE.parent
DEFAULT_CONFIG = SKILL_DIR / "config.json"
UA = "Mozilla/5.0 (compatible; ai-koubo/1.0)"
WEEKDAYS = "一二三四五六日"
FEEDS = (
    ("x", "feed-x.json", "feed_x"),
    ("podcasts", "feed-podcasts.json", "feed_podcasts"),
    ("blogs", "feed-blogs.json", "feed_blogs"),
)


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path=None, vertical=None):
    """Load config.json and merge the chosen vertical's overrides (ai = base config)."""
    with open(path or DEFAULT_CONFIG, "r", encoding="utf-8") as f:
        base = json.load(f)
    verticals = base.get("verticals") or {}
    key = str(vertical or base.get("vertical") or "ai").strip().lower()
    if key in ("", "ai"):
        base["vertical"] = "ai"
        base.setdefault("vertical_label", base.get("verticalLabel", "AI 圈"))
        return base
    if key not in verticals:
        raise ValueError(f"未知方向: {key}（可选: ai, {', '.join(k for k in verticals if k != 'ai')}）")
    v = verticals[key]
    merged = _deep_merge(base, {k: val for k, val in v.items() if k != "out_subdir"})
    merged["vertical"] = key
    merged["vertical_label"] = v.get("label", key)
    merged["out_subdir"] = v.get("out_subdir", key + "-koubo")
    return merged


def fetch_json(url, timeout=10, retries=1):
    err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), None
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(0.8)
    return None, err


def _fallback_cache(cache_root, filename, today_file):
    """Try today's file first (earlier run), then newest previous day cache."""
    cached = sorted(
        p for p in cache_root.glob(f"*/{filename}")
        if p.resolve() != today_file.resolve()
    )
    for cand in [today_file] + list(reversed(cached)):
        if cand.exists():
            try:
                return json.loads(cand.read_text(encoding="utf-8")), cand
            except Exception:
                continue
    return None, None


def _write_json_atomic(target, data):
    try:
        tmp = target.with_suffix(target.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        pass


def load_feed(cache_root, day_dir, filename, url, warnings, ttl_minutes=0):
    """Return (data, stale). Uses a fresh local copy within `ttl_minutes` when present."""
    target = day_dir / filename
    if ttl_minutes and target.exists():
        try:
            age = time.time() - target.stat().st_mtime
            if age <= ttl_minutes * 60:
                cached = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached:
                    return cached, False  # fresh enough: skip network entirely
        except Exception:
            pass
    data, err = fetch_json(url)
    if data is not None:
        _write_json_atomic(target, data)
        return data, False
    data, used = _fallback_cache(cache_root, filename, target)
    if data is not None:
        warnings.append(f"{filename} 在线拉取失败（{err}），已回退到缓存：{used}")
        return data, True
    warnings.append(f"{filename} 在线拉取失败（{err}），且无缓存可用")
    return None, True


def _trim(text, limit):
    text = (text or "").strip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + "……（后略）"
    return text


def _score(tweet):
    return (
        int(tweet.get("likes") or 0)
        + 3 * int(tweet.get("retweets") or 0)
        + 2 * int(tweet.get("replies") or 0)
    )


def build_brief(cfg, feeds, flags, warnings, now):
    sel = cfg.get("selection", {})
    max_builders = int(sel.get("max_builders", 20))
    max_tweets = int(sel.get("max_tweets_per_builder", 3))
    tweet_cap = int(sel.get("tweet_char_cap", 700))
    feed_x, feed_pod, feed_blog = feeds

    builders, raw_tweets = [], 0
    for raw in (feed_x or {}).get("x", []):
        tweets = []
        for t in raw.get("tweets", []):
            tweets.append(
                {
                    "id": t.get("id"),
                    "text": _trim(t.get("text"), tweet_cap),
                    "createdAt": t.get("createdAt"),
                    "url": t.get("url"),
                    "likes": int(t.get("likes") or 0),
                    "retweets": int(t.get("retweets") or 0),
                    "replies": int(t.get("replies") or 0),
                    "score": _score(t),
                }
            )
        raw_tweets += len(tweets)
        tweets.sort(key=lambda x: x["score"], reverse=True)
        if not tweets:
            continue
        builders.append(
            {
                "name": raw.get("name") or raw.get("handle"),
                "handle": raw.get("handle"),
                "topScore": max(t["score"] for t in tweets),
                "tweets": tweets[:max_tweets],
            }
        )
    builders.sort(key=lambda b: b["topScore"], reverse=True)
    builders = builders[:max_builders]

    podcasts = []
    for p in (feed_pod or {}).get("podcasts", [])[: int(sel.get("max_podcasts", 2))]:
        tr = (p.get("transcript") or "").strip()
        podcasts.append(
            {
                "name": p.get("name"),
                "title": p.get("title"),
                "url": p.get("url"),
                "publishedAt": p.get("publishedAt"),
                "transcriptChars": len(tr),
                "transcriptHead": _trim(tr, int(sel.get("transcript_head_chars", 3000))),
            }
        )

    blogs = []
    for b in (feed_blog or {}).get("blogs", [])[: int(sel.get("max_blogs", 3))]:
        blogs.append(
            {
                "name": b.get("name"),
                "title": b.get("title"),
                "url": b.get("url"),
                "publishedAt": b.get("publishedAt"),
                "author": b.get("author", ""),
                "contentHead": _trim(b.get("content"), int(sel.get("blog_content_chars", 2500))),
            }
        )

    return {
        "date": now.strftime("%Y-%m-%d"),
        "weekday": f"星期{WEEKDAYS[now.weekday()]}",
        "preparedAt": now.isoformat(timespec="seconds"),
        "feeds": {
            "x": {"generatedAt": (feed_x or {}).get("generatedAt"), "stale": flags.get("x", True)},
            "podcasts": {"generatedAt": (feed_pod or {}).get("generatedAt"), "stale": flags.get("podcasts", True)},
            "blogs": {"generatedAt": (feed_blog or {}).get("generatedAt"), "stale": flags.get("blogs", True)},
        },
        "stats": {
            "builders": len(builders),
            "tweets": sum(len(b["tweets"]) for b in builders),
            "tweetsRaw": raw_tweets,
            "podcasts": len(podcasts),
            "blogs": len(blogs),
        },
        "builders": [{k: v for k, v in b.items() if k != "topScore"} for b in builders],
        "podcasts": podcasts,
        "blogs": blogs,
        "warnings": warnings,
    }


def merge_extra_items(watch_items, extra_items, brief):
    """Dedupe by id across sources; drop live-X items already in the follow-builders feed."""
    feed_tweet_ids = {
        str(t.get("id")) for b in brief.get("builders", []) for t in b.get("tweets", []) if t.get("id")
    }
    seen_ids, merged = set(), []
    for it in list(watch_items) + list(extra_items):
        key = it.get("id")
        if not key or key in seen_ids:
            continue
        if key.startswith("xlive-") and key.split("xlive-", 1)[1] in feed_tweet_ids:
            continue
        seen_ids.add(key)
        merged.append(it)
    return merged


def _fetch_all_feeds(cfg, cache_root, day_dir, warnings):
    src = cfg["sources"]
    ttl = float(cfg.get("runtime", {}).get("feed_cache_minutes", 20))
    deadline = float(cfg.get("runtime", {}).get("feeds_deadline_s", 25))
    jobs = [
        (key, (lambda filename=filename, url_key=url_key: load_feed(
            cache_root, day_dir, filename, src[url_key], warnings, ttl_minutes=ttl)))
        for key, filename, url_key in FEEDS
    ]
    res, errs, pend = run_jobs(jobs, deadline=deadline, max_workers=3, prefix="feeds")
    feeds, flags = [], {}
    for key, filename, url_key in FEEDS:
        if key in res:
            data, stale = res[key]
        else:
            reason = f"{type(errs[key]).__name__}: {str(errs[key])[:80]}" if key in errs else f"timeout>{deadline:.0f}s"
            data, used = _fallback_cache(cache_root, filename, day_dir / filename)
            if data is not None:
                warnings.append(f"{filename} 拉取异常（{reason}），已回退到缓存：{used}")
            else:
                warnings.append(f"{filename} 拉取异常（{reason}），且无缓存可用")
            stale = True
        flags[key] = stale
        feeds.append(data)
    return feeds, flags


def prepare_feeds(out_dir, config=None, vertical=None, fast=False):
    """Fetch all feeds + extra hot sources, build brief.json, return (brief, day_dir, out).

    fast=True is used by the live dashboard: it skips article full-text enrichment and
    comment fetching (the slow tail), so a refresh finishes in a few seconds; details are
    fetched on demand when the user selects one event.
    """
    t_start = time.time()
    cfg_path = config or str(DEFAULT_CONFIG)
    cfg = load_config(cfg_path, vertical)
    now = datetime.now().astimezone()
    now_utc = now.astimezone(timezone.utc)
    out = Path(out_dir).expanduser().resolve()
    cache_root = out / ".cache"
    day_dir = cache_root / now.strftime("%Y-%m-%d")
    shared_dir = cache_root / "shared"
    day_dir.mkdir(parents=True, exist_ok=True)
    runtime = cfg.get("runtime", {})
    stage_deadline = float(runtime.get("stage_deadline_s", 40))
    warnings, timings = [], {}

    def timed(name, fn):
        def _run():
            t0 = time.time()
            try:
                return fn()
            finally:
                timings[name] = round(time.time() - t0, 2)
        return _run

    anth_cache = str(shared_dir / "anthropic_pages.json")
    use_fb = bool(cfg.get("follow_builders", True))
    stage_jobs = []
    if use_fb:
        stage_jobs.append(("feeds", timed("feeds", lambda: _fetch_all_feeds(cfg, cache_root, day_dir, []))))
    stage_jobs += [
        ("extra", timed("extra", lambda: collect_extra(cfg, now_utc, []))),
        ("watch", timed("watch", lambda: collect_watch(cfg, now_utc, [], cache_path=anth_cache))),
    ]
    res, errs, pend = run_jobs(stage_jobs, deadline=stage_deadline + 5, max_workers=3, prefix="stage")

    # ---- follow-builders feeds (AI vertical only; tech/other verticals skip it) ----
    if not use_fb:
        feeds, flags = [None, None, None], {k: True for k, _, _ in FEEDS}
    elif "feeds" in res:
        feeds, flags = res["feeds"]
    else:
        reason = f"{type(errs['feeds']).__name__}: {str(errs['feeds'])[:100]}" if "feeds" in errs else "stage timeout"
        warnings.append(f"follow-builders 采集阶段失败（{reason}），本次不含其素材")
        feeds, flags = [None, None, None], {k: True for k, _, _ in FEEDS}
    brief = build_brief(cfg, feeds, flags, warnings, now)
    brief["vertical"] = cfg.get("vertical", "ai")
    brief["verticalLabel"] = cfg.get("vertical_label") or cfg.get("verticalLabel") or "AI 圈"

    # ---- extra + watch (independent: one failing never drops the other) ----
    extra_items, st_extra, w_extra = [], {}, []
    if "extra" in res:
        extra_items, st_extra, w_extra = res["extra"]
    elif "extra" in errs:
        msg = f"{type(errs['extra']).__name__}: {str(errs['extra'])[:100]}"
        st_extra = {"stage": {"ok": False, "error": msg}}
        w_extra = [f"扩展源阶段异常：{msg}"]
    else:
        st_extra = {"stage": {"ok": False, "error": "stage timeout"}}
        w_extra = [f"扩展源阶段超过 {stage_deadline:.0f}s 预算"]

    watch_items, st_watch, w_watch = [], {}, []
    if "watch" in res:
        watch_items, st_watch, w_watch = res["watch"]
    elif "watch" in errs:
        msg = f"{type(errs['watch']).__name__}: {str(errs['watch'])[:100]}"
        st_watch = {"stage": {"ok": False, "error": msg}}
        w_watch = [f"一手雷达阶段异常：{msg}"]
    else:
        st_watch = {"stage": {"ok": False, "error": "stage timeout"}}
        w_watch = [f"一手雷达阶段超过 {stage_deadline:.0f}s 预算"]

    warnings.extend(w_extra)
    warnings.extend(w_watch)
    status = {**st_extra, **st_watch}
    brief["sourceStatus"] = status

    sel = cfg.get("selection", {})
    merged_extra = merge_extra_items(watch_items, extra_items, brief)
    excl = cfg.get("exclude_item_regex")
    if excl:
        rx = re.compile(excl)
        merged_extra = [x for x in merged_extra if not rx.search((x.get("title") or "") + " " + (x.get("text") or "")[:160])]

    t_enrich = time.time()
    enrich_n = 0 if fast else int(sel.get("enrich_top", 6))
    if enrich_n > 0:
        art.enrich_items(
            merged_extra, now_utc, warnings, limit=enrich_n,
            deadline=float(runtime.get("enrich_deadline_s", 15)),
        )
    timings["enrich"] = round(time.time() - t_enrich, 2)

    t_rank = time.time()
    all_items = ev.signals_from_brief(brief) + merged_extra
    events = ev.rank_events(all_items, cfg, int(sel.get("events_top", 8)))
    filled = 0
    if not fast:
        try:
            filled = enrich_event_comments(
                events, warnings,
                top_events=int(sel.get("comment_events_top", 3)),
                deadline=float(runtime.get("comments_deadline_s", 9)),
            )
        except Exception as exc:  # noqa: BLE001  (never let comment fetch break a run)
            filled = 0
            warnings.append(f"事件评论区补充失败：{type(exc).__name__}")
    timings["comments"] = filled
    brief["events"] = events
    brief["fast"] = bool(fast)

    top_ids = {i.get("id") for e in events for i in e.get("items", [])}
    singles = [
        x for x in sorted(merged_extra, key=lambda x: (x["heat"], x["controversy"]), reverse=True)
        if x["id"] not in top_ids
    ][: int(sel.get("extra_items_top", 12))]
    keep = ("id", "platform", "source", "kind", "title", "text", "fulltext", "url", "publishedAt", "heat", "controversy", "engagement", "vip", "vip_match")
    brief["extra_signals"] = [{k: x.get(k) for k in keep} for x in singles]

    # VIP / first-party radar: who just posted or released something?
    vip_items = [x for x in merged_extra if x.get("kind") in ("firstparty", "video", "vip_news", "blogger")]
    prio = {"video": 0, "firstparty": 1, "vip_news": 2, "blogger": 3}

    def _age_h(it):
        try:
            return (now_utc - datetime.fromisoformat(it["publishedAt"])).total_seconds() / 3600.0
        except Exception:
            return 999.0

    vip_items.sort(key=lambda x: (0 if _age_h(x) <= 18 else 1, prio.get(x.get("kind"), 9), -x["heat"]))
    brief["vip_signals"] = [{k: x.get(k) for k in keep} for x in vip_items[: int(sel.get("vip_top", 12))]]

    brief["gate"] = ev.publish_gate(events, all_items, cfg, now)
    timings["rank"] = round(time.time() - t_rank, 2)
    timings["total"] = round(time.time() - t_start, 2)
    timings["stagePending"] = list(pend)
    brief["timing"] = timings
    brief["stats"]["extraItems"] = len(merged_extra)
    brief["stats"]["watchItems"] = len(watch_items)
    brief["stats"]["events"] = len(events)
    brief["stats"]["vipSignals"] = len(brief["vip_signals"])
    brief["warnings"] = warnings
    _write_json_atomic(day_dir / "brief.json", brief)
    return brief, day_dir, out


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="Fetch follow-builders feeds -> brief.json")
    ap.add_argument("--out-dir", default=str(Path.cwd() / "output" / "ai-koubo"))
    ap.add_argument("--config", default=None)
    ap.add_argument("--vertical", default=None, help="ai（默认）或 tech")
    args = ap.parse_args(argv)
    brief, day_dir, out = prepare_feeds(args.out_dir, args.config, vertical=args.vertical)
    print(
        json.dumps(
            {
                "ok": True,
                "date": brief["date"],
                "weekday": brief["weekday"],
                "brief": str(day_dir / "brief.json"),
                "stats": brief["stats"],
                "timing": brief.get("timing"),
                "warnings": brief["warnings"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
