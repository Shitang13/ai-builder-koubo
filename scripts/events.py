#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scoring, clustering and alert selection for multi-platform AI signals.

Item = {
  id, platform, source, kind(social|hn|news|model|repo|podcast|blog),
  title, text, url, author, publishedAt,
  heat (0-100), controversy (0-1), engagement{}, top_comments[], tags[]
}
Stdlib only.
"""
import math
import re
from collections import defaultdict
from datetime import datetime

CONTROVERSY_WORDS = [
    # zh
    "争议", "质疑", "翻车", "打脸", "炮轰", "怒批", "起诉", "封杀", "禁令", "禁止", "限制",
    "管制", "警告", "泄露", "失控", "造假", "剽窃", "抄袭", "骂", "反对", "抗议", "不公平",
    "危机", "风险", "下架", "罚款", "调查", "叫停", "失控", "离谱", " scam", "骗",
    # en
    "scandal", "accused", "prohibit", "banned", "ban ", "lawsuit", "sue ", "criticiz",
    "backlash", "controvers", "warning", "restrict", "export control", "off-script",
    "misuse", "threat", "debate", "feud", "slams", "blast", "outrage", "leak",
    "prohibit", "not intelligent", "where is all the improvement", "can't give you",
    "won't finish", "refuse", "denied", "killed", "layoff", "crisis", "risk", "sabotage",
]

TOP_ENTITIES = [
    "openai", "anthropic", "claude", "gpt", "chatgpt", "nvidia", "kimi", "deepseek",
    "qwen", "gemini", "google", "microsoft", "apple", "meta", "mistral", "grok", "xai",
    "epic", "congress", "llama", "siri", "tokenizer", "voyager", "opus", "sonnet",
]

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "after", "over", "into", "amid",
    "says", "said", "new", "its", "his", "her", "their", "has", "have", "are", "was",
    "will", "why", "how", "what", "who", "when", "where", "you", "your", "not", "but",
    "about", "more", "than", "out", "now", "just", "via", "com", "www", "http", "https",
    "news", "report", "reports", "today", "day", "week", "year", "first", "two", "one",
    "top", "best", "ai",
}


def one_line(text):
    return " ".join((text or "").split())


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def kw_hits(text):
    t = (text or "").lower()
    return sum(1 for w in CONTROVERSY_WORDS if w in t)


def text_controversy(text, base=0.08, step=0.13, cap=0.95):
    hits = kw_hits(text)
    return round(min(cap, base + step * hits), 2), hits


# -- heat normalizers (0-100) -------------------------------------------------

def norm_tweet_heat(likes, retweets, replies):
    score = (likes or 0) + 3 * (retweets or 0) + 2 * (replies or 0)
    return round(min(100.0, 30 + 14 * math.log10(1 + score)), 1)


def norm_hn_heat(points, comments):
    return round(min(100.0, 35 + 0.06 * (points or 0) + 0.10 * (comments or 0)), 1)


def norm_news_heat(age_hours, text):
    heat = 38.0
    if age_hours <= 4:
        heat += 10
    elif age_hours <= 12:
        heat += 5
    low = (text or "").lower()
    if any(e in low for e in TOP_ENTITIES):
        heat += 8
    return round(min(90.0, heat), 1)


def norm_hf_heat(likes):
    return round(min(100.0, 45 + 10 * math.log10(1 + (likes or 0))), 1)


def norm_gh_heat(stars):
    return round(min(95.0, 40 + 12 * math.log10(1 + (stars or 0))), 1)


def feed_heat(base, age_hours, ct=0.0):
    """Heat for first-party feeds / VIP radar items: base + freshness + controversy."""
    bonus = 12.0 if age_hours <= 2 else 8.0 if age_hours <= 6 else 4.0 if age_hours <= 12 else 0.0
    return round(min(100.0, base + bonus + 8.0 * (ct or 0.0)), 1)


def hn_controversy(points, comments, text):
    ratio = (comments or 0) / max(1.0, (points or 0) + (comments or 0))
    return round(clamp(0.08 + 1.1 * ratio + 0.10 * kw_hits(text), 0.0, 0.95), 2)


# -- follow-builders brief -> signals ------------------------------------------

def signals_from_brief(brief):
    items = []
    for b in brief.get("builders", []):
        for t in b.get("tweets", []):
            text = t.get("text") or ""
            crowd, _ = text_controversy(text)
            reply_ratio = (t.get("replies") or 0) / max(30.0, t.get("likes") or 0)
            items.append({
                "id": f"x-{t.get('id')}",
                "platform": "X",
                "source": f"X @{b.get('handle')}",
                "kind": "social",
                "title": f"{b.get('name')}：{one_line(text)[:78]}",
                "text": text,
                "url": t.get("url"),
                "author": b.get("name"),
                "publishedAt": t.get("createdAt"),
                "heat": norm_tweet_heat(t.get("likes"), t.get("retweets"), t.get("replies")),
                "controversy": round(clamp(max(crowd, 0.08 + min(0.35, 2.0 * reply_ratio))), 2),
                "engagement": {
                    "likes": t.get("likes", 0),
                    "retweets": t.get("retweets", 0),
                    "replies": t.get("replies", 0),
                },
                "top_comments": [],
                "tags": [],
            })
    for p in brief.get("podcasts", []):
        items.append({
            "id": f"pod-{p.get('url')}",
            "platform": "Podcast",
            "source": f"播客 {p.get('name')}",
            "kind": "podcast",
            "title": f"{p.get('name')}：{p.get('title')}",
            "text": one_line(p.get("transcriptHead"))[:600],
            "url": p.get("url"),
            "author": p.get("name"),
            "publishedAt": p.get("publishedAt"),
            "heat": 60.0,
            "controversy": 0.12,
            "engagement": {},
            "top_comments": [],
            "tags": [],
        })
    for b in brief.get("blogs", []):
        items.append({
            "id": f"blog-{b.get('url')}",
            "platform": "Blog",
            "source": f"博客 {b.get('name')}",
            "kind": "blog",
            "title": f"{b.get('name')}：{b.get('title')}",
            "text": one_line(b.get("contentHead"))[:600],
            "url": b.get("url"),
            "author": b.get("author") or b.get("name"),
            "publishedAt": b.get("publishedAt"),
            "heat": 56.0,
            "controversy": 0.12,
            "engagement": {},
            "top_comments": [],
            "tags": [],
        })
    return items


# -- canonical event tags (order matters: specific before broad) ---------------

CANON = [
    ("openai-agent-mess", "OpenAI Agent 失控与内部模型开放", r"off-script|internal ai models|internal models|virtual wedding|planning a wedding|writing poetry|婚礼|写诗|unreleased models|early access to unreleased|unreleased ai model"),
    ("anthropic-ai-autonomy", "Anthropic 自我改进 AI 与新防护", r"self-improving|self improving|自我改进|new safeguards|curb ai autonomy|ai autonomy|speed limit on ai self-improvement|safeguards on ai research|curb ai misuse"),
    ("lex-claude-code-video", "Lex Fridman 对话 Claude Code 创造者", r"claude code creator|anthropic engineering|history of programming"),
    ("xai-grok-news", "xAI / Grok 动态", r"\bxai\b|\bgrok\b"),
    ("claude-constitution", "Claude 宪法更新", r"constitution|宪法"),
    ("ai-chip-export", "美国 AI 芯片出口管制", r"chip export|export control|export restriction|export restrict|晶片出口|芯片出口|晶片管制|出口管制|ai chip"),
    ("openai-voyager", "OpenAI Voyager", r"\bvoyager\b"),
    ("gpt-ada", "GPT-Ada 与物理研究", r"gpt[-\s]?ada|gpt.?ada"),
    ("kimi-k3", "Kimi K3.2 Flash", r"\bkimi\b"),
    ("epic-ai-training", "Epic 禁止 AI 用其内容训练", r"epic games"),
    ("claude-tokenizer", "Claude tokenizer 争议", r"tokenizer"),
    ("claude-56", "Claude Opus/Sonnet 5.6 发布", r"opus\s*5\.6|sonnet\s*5\.6|opus5\.6|sonnet5\.6|claude\s*5\.6"),
    ("mrbeast-ai-book", "MrBeast 新书 AI 争议", r"mrbeast|pangram"),
    ("claude-xss", "Claude 安全审计权限争议", r"xss audit|defense access"),
    ("ai-bubble-doubt", "AI 是否被高估", r"where is all the improvement|not intelligent|isn't intelligent|ai bubble|overhyped|ai 泡沫|ai泡沫"),
    ("ai-cyber-risk", "AI 与网络安全", r"cyber|网络安全|cryptograph|密码学|网络攻击"),
    ("ai-agents-philosophers", "AI Agent 向哲学家求救", r"existential pleas|philosopher|哲学家"),
    ("anthropic-rattle", "Anthropic rattle 开源项目", r"\brattle\b"),
    ("deepseek-v4", "DeepSeek V4", r"deepseek"),
    ("qwen-4", "Qwen 4", r"\bqwen\b"),
    ("gemini", "Gemini 动态", r"\bgemini\b"),
    ("grok", "Grok 动态", r"\bgrok\b"),
    ("meta-muse", "Meta Muse 模型", r"muse-glimmer|meta-models"),
    ("mistral-nemochonk", "Mistral NemoChonk", r"nemochonk"),
    ("anthropic-research-change", "Anthropic 谈 AI 如何改变 AI 研究", r"how ai is changing ai research"),
    ("nvidia-scandal", "Nvidia 丑闻余波", r"nvidia"),
    ("new-model-release", "新模型发布与上新", r"新模型|模型发布|发布.{0,8}模型|模型上线|上线.{0,8}模型|new model|model launch|releases? .{0,12}model|放出.{0,4}模型|开源模型", "模型发布"),
    ("ai-apps", "AI 应用与工具", r"ai\s*工具|ai\s*应用|ai\s*编程|ai\s*写作|ai\s*绘画|ai\s*视频|豆包|元宝|通义|文心|智谱", "应用与生态"),
]
AI_CAT = {
    "openai-agent-mess": "大厂动态", "anthropic-ai-autonomy": "安全与争议", "lex-claude-code-video": "应用与生态",
    "xai-grok-news": "大厂动态", "claude-constitution": "安全与争议", "ai-chip-export": "芯片算力",
    "openai-voyager": "模型发布", "gpt-ada": "模型发布", "kimi-k3": "模型发布", "epic-ai-training": "安全与争议",
    "claude-tokenizer": "模型发布", "claude-56": "模型发布", "mrbeast-ai-book": "安全与争议",
    "claude-xss": "安全与争议", "ai-bubble-doubt": "行业趋势", "ai-cyber-risk": "安全与争议",
    "ai-agents-philosophers": "应用与生态", "anthropic-rattle": "应用与生态", "deepseek-v4": "模型发布",
    "qwen-4": "模型发布", "gemini": "模型发布", "grok": "模型发布", "meta-muse": "模型发布",
    "mistral-nemochonk": "模型发布", "anthropic-research-change": "行业趋势", "nvidia-scandal": "芯片算力",
    "new-model-release": "模型发布", "ai-apps": "应用与生态",
}
CANON = [(t[0], t[1], t[2], t[3] if len(t) > 3 else AI_CAT.get(t[0], "AI 动态")) for t in CANON]
_CANON_COMPILED = [(tag, label, re.compile(rx, re.I)) for tag, label, rx, _ in CANON]


def compile_canon(canon):
    """Compile (tag, label, regex[, category]) rows; falls back to the built-in AI CANON."""
    rows = canon if canon else CANON
    norm = [(r[0], r[1], r[2], r[3] if len(r) > 3 else "综合") for r in rows]
    return norm, [(r[0], r[1], re.compile(r[2], re.I)) for r in norm], {r[0]: r[3] for r in norm}


def canonical_key(text, compiled=None):
    low = (text or "").lower()
    for tag, label, rx in (compiled if compiled is not None else _CANON_COMPILED):
        if rx.search(low):
            return tag, label
    return None, None


def _tokens(text):
    toks = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
    # pure numbers (years like 2027, model digits like 001) are not topics; they caused
    # unrelated Chinese headlines to merge in fallback clustering.
    return {t for t in toks if t not in STOPWORDS and not t.isdigit()}


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def cluster_items(items, canon=None):
    """Return list of (event_id, label, [items]) groups. `canon` allows per-vertical tags."""
    rows, compiled, cat_by_tag = compile_canon(canon)
    label_by_tag = {t: lbl for t, lbl, _, _ in rows}
    canon_groups = defaultdict(list)
    rest = []
    for item in items:
        tag, label = canonical_key((item.get("title") or "") + " " + (item.get("text") or "")[:200], compiled)
        if tag:
            canon_groups[tag].append(item)
            item["tags"] = [tag]
        else:
            rest.append(item)

    groups = []
    for tag, its in canon_groups.items():
        groups.append((f"tag:{tag}", label_by_tag.get(tag, tag), its, cat_by_tag.get(tag, "综合")))

    # fallback: union-find by token Jaccard for non-canonical items
    parent = list(range(len(rest)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    toks = [_tokens(i.get("title") or "") for i in rest]
    for a in range(len(rest)):
        if not toks[a]:
            continue
        for b in range(a + 1, len(rest)):
            if toks[b] and _jaccard(toks[a], toks[b]) >= 0.34:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra
    buckets = defaultdict(list)
    for idx in range(len(rest)):
        buckets[find(idx)].append(rest[idx])
    for members in buckets.values():
        top = max(members, key=lambda x: x.get("heat", 0))
        label = one_line(top.get("title"))[:34]
        eid = members[0]["id"] if len(members) == 1 else "evt:" + str(abs(hash(label)) % 10**8)
        groups.append((eid, label, members, "综合"))
    return groups


STORY_MAP = {
    # 同一故事链的规范标签归并到一个 story，用于冷却/去重，避免同一天反复讲同一件事
    "openai-voyager": "openai-voyager-program",
    "gpt-ada": "openai-voyager-program",
    "openai-agent-mess": "openai-voyager-program",
    "claude-56": "claude-56",
    "claude-tokenizer": "claude-56",
    "claude-xss": "claude-56",
    "claude-constitution": "anthropic-safety",
    "anthropic-ai-autonomy": "anthropic-safety",
}


def level_for(score, controversy, cfg):
    m = cfg.get("monitor", {})
    if score >= m.get("breaking_score", 150):
        return "突发"
    if score >= m.get("high_score", 125):
        return "高热"
    if controversy >= m.get("controversy_alert", 0.65):
        return "争议"
    return "热点"


def rank_events(items, cfg, top_n=None):
    sel = cfg.get("selection", {})
    top_n = top_n or int(sel.get("events_top", 8))
    per = int(sel.get("items_per_event", 6))
    events = []
    canon = cfg.get("canon")
    for eid, label, members, category in cluster_items(items, canon=canon):
        members = sorted(members, key=lambda x: (x.get("heat", 0), x.get("controversy", 0)), reverse=True)
        platforms = sorted({m.get("platform") for m in members})
        sources = sorted({m.get("source") for m in members})
        max_heat = max(m.get("heat", 0) for m in members)
        max_ct = max(m.get("controversy", 0) for m in members)
        n = len(members)
        score = (
            max_heat
            + 4 * (len(platforms) - 1)
            + 3 * min(len(sources) - 1, 4)
            + 15 * max_ct
            + 2.5 * min(n - 1, 5)
        )
        if len(platforms) >= 2 and any(m.get("kind") in ("news", "hn") for m in members):
            score += 4
        if any(m.get("vip") or m.get("kind") in ("firstparty", "vip_news", "video") for m in members):
            score += 5
        # v5: no hard cap. Capping at 125 made 7/8 events tie and destroyed ranking signal.
        score = round(score, 1)
        tag = eid.split("tag:", 1)[1] if eid.startswith("tag:") else None
        story = STORY_MAP.get(tag, tag) if tag else eid
        slim = []
        for m in members[:per]:
            slim.append({
                "id": m.get("id"),
                "platform": m.get("platform"),
                "source": m.get("source"),
                "kind": m.get("kind"),
                "title": m.get("title"),
                "text": one_line(m.get("text"))[:520],
                "fulltext": one_line(m.get("fulltext"))[:900],
                "url": m.get("url"),
                "publishedAt": m.get("publishedAt"),
                "heat": m.get("heat"),
                "controversy": m.get("controversy"),
                "engagement": m.get("engagement", {}),
                "top_comments": m.get("top_comments", [])[:6],
                "hn_url": m.get("hn_url"),
                "vip": bool(m.get("vip")),
            })
        events.append({
            "id": eid,
            "story": story,
            "label": label,
            "category": category,
            "score": score,
            "max_heat": max_heat,
            "controversy": max_ct,
            "level": level_for(score, max_ct, cfg),
            "platforms": platforms,
            "sources": sources,
            "n_items": n,
            "items": slim,
        })
    events.sort(key=lambda e: (e["score"], e["controversy"]), reverse=True)
    return events[:top_n]


def pick_alerts(events, state, cfg, now, force=False):
    """Choose events worth a flash script, honouring cooldown and escalation."""
    m = cfg.get("monitor", {})
    cooldown = float(m.get("cooldown_hours", 4))
    alert_score = float(m.get("alert_score", 68))
    hot_th = float(m.get("hot_signal_threshold", 82))
    ct_th = float(m.get("controversy_alert", 0.65))
    clusters = state.setdefault("clusters", {})
    alerts = []
    seen_stories = set()
    for ev in events:
        qualifies = (
            ev["score"] >= alert_score
            or ev["max_heat"] >= hot_th
            or (ev["controversy"] >= ct_th and ev["max_heat"] >= 55)
        )
        if not qualifies:
            continue
        skey = ev.get("story") or ev["id"]
        if skey in seen_stories:
            continue  # only the highest-scoring event of a story can alert in one pass
        rec = clusters.get(skey) or clusters.get(ev["id"])
        reason = "new"
        if rec and not force:
            last = datetime.fromisoformat(rec["last_alert"])
            elapsed_h = (now - last).total_seconds() / 3600.0
            escalated = ev["score"] >= float(rec.get("score", 0)) + 12 and elapsed_h >= 1.0
            if elapsed_h < cooldown and not escalated:
                continue
            reason = "escalated" if escalated else "re-alert"
        seen_stories.add(skey)
        alerts.append({**ev, "alert_reason": reason, "stateKey": skey})
    # VIP / first-party events jump the queue; then score, then controversy
    alerts.sort(
        key=lambda e: (
            any(i.get("vip") for i in e.get("items", [])),
            e["score"],
            e["controversy"],
        ),
        reverse=True,
    )
    return alerts[: int(m.get("max_alerts", 2))]


LOW_SIGNAL_RE = re.compile(
    r"tips|prompts|how to|tutorial|webinar|newsletter|weekly|roundup|recap|guide to|best practices|"
    r"what's new|what.s new|customer stor|case study|podcast|episode|office hours",
    re.I,
)


def is_low_signal(title):
    return bool(LOW_SIGNAL_RE.search(title or ""))


def publish_gate(events, items, cfg, now):
    """Decide whether today's material is hot enough to write about at all.

    go = an event clears the score bar OR a fresh first-party / VIP video signal exists
         OR a multi-platform resonant event clears the secondary bar.
    If not, the caller must stay silent (no forced daily script).
    """
    g = cfg.get("gate", {})
    if not g.get("enabled", True):
        return {"go": True, "reasons": ["gate disabled"], "topScore": events[0]["score"] if events else 0}
    min_score = float(g.get("min_event_score", 112))
    multi_score = float(g.get("multi_platform_score", 104))
    fresh_h = float(g.get("firstparty_fresh_hours", 18))
    min_fp_heat = float(g.get("min_firstparty_heat", 68))
    fresh_fp, fresh_vip = [], []
    for it in items:
        kind = it.get("kind")
        if kind not in ("firstparty", "video", "vip_news"):
            continue
        if kind == "firstparty" and is_low_signal(it.get("title")):
            continue
        try:
            age = (now - datetime.fromisoformat(it["publishedAt"])).total_seconds() / 3600.0
        except Exception:
            age = 0.0
        if age <= fresh_h and age >= -2 and it.get("heat", 0) >= min_fp_heat:
            (fresh_fp if kind in ("firstparty", "video") else fresh_vip).append(it)
    top = events[0] if events else None
    reasons, go = [], False
    if top and top["score"] >= min_score:
        go = True
        reasons.append(f"事件榜第一「{top['label']}」热度 {top['score']} ≥ {min_score}")
    if fresh_fp:
        go = True
        fp = sorted(fresh_fp, key=lambda x: x["heat"], reverse=True)[0]
        reasons.append(f"新的一线一手发声：{fp['source']}《{fp['title'][:46]}》（热度 {fp['heat']}）")
    if top and top["score"] >= multi_score and len(top.get("platforms", [])) >= 3 and top.get("n_items", 0) >= 4:
        go = True
        reasons.append(f"多平台共振：{top['label']} 覆盖 {len(top['platforms'])} 个平台、{top['n_items']} 条")
    if fresh_vip:
        go = True
        v = sorted(fresh_vip, key=lambda x: x["heat"], reverse=True)[0]
        reasons.append(f"VIP 雷达新动向：{v['title'][:46]}（热度 {v['heat']}）")
    if not go:
        reasons.append(f"最高事件热度 {top['score'] if top else 0} 未达 {min_score}，且没有新的一线一手发声 → 不硬写")
    return {
        "go": go,
        "reasons": reasons,
        "topScore": top["score"] if top else 0,
        "topEvent": top["label"] if top else "",
        "freshFirstparty": [
            {"source": i["source"], "title": i["title"], "heat": i["heat"], "url": i["url"], "publishedAt": i.get("publishedAt")}
            for i in sorted(fresh_fp, key=lambda x: x["heat"], reverse=True)[:4]
        ],
        "freshVip": [
            {"source": i["source"], "title": i["title"], "heat": i["heat"], "url": i["url"], "publishedAt": i.get("publishedAt")}
            for i in sorted(fresh_vip, key=lambda x: x["heat"], reverse=True)[:4]
        ],
        "checkedAt": now.isoformat(timespec="seconds"),
    }
