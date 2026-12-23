#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render prompt from brief.json (daily | flash), write prompt/material files."""
import argparse, json, sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
WEEKDAYS = "一二三四五六日"
KIND_LABEL = {"firstparty": "官方一手", "video": "名博/官方视频", "vip_news": "VIP 媒体快讯", "blogger": "知名博主"}


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _one(text):
    return " ".join((text or "").split())


def _eng(eng):
    if not eng:
        return ""
    if "points" in eng or "comments" in eng:
        return f"points {eng.get('points', 0)} / comments {eng.get('comments', 0)}"
    if "likes" in eng or "retweets" in eng:
        return f"赞 {eng.get('likes', 0)} / 转 {eng.get('retweets', 0)} / 评 {eng.get('replies', 0)}"
    if "stars" in eng:
        return f"stars {eng.get('stars', 0)} / forks {eng.get('forks', 0)}"
    if "downloads" in eng:
        return f"likes {eng.get('likes', 0)} / downloads {eng.get('downloads', 0)}"
    if "hot" in eng:
        return f"热度值 {eng.get('hot', 0)}"
    return ""


def _meta_line(it):
    e = _eng(it.get("engagement") or {})
    return (f"[{it.get('platform')} · {it.get('source')}｜热度 {it.get('heat')}｜争议 {it.get('controversy')}"
            + (f"｜{e}" if e else "") + "]")


def fmt_events(events):
    if not events:
        return ["- 今日未聚合到跨平台事件（各源可能均无高热内容）。"]
    lines = []
    for i, e in enumerate(events, 1):
        lines.append(
            f"### 事件 {i}｜{e.get('category') or '综合'}｜{e.get('label')}｜事件热度 {e.get('score')}｜"
            f"最高单条热度 {e.get('max_heat')}｜争议度 {e.get('controversy')}｜"
            f"平台：{'、'.join(e.get('platforms', []))}｜共 {e.get('n_items')} 条"
        )
        for it in e.get("items", []):
            lines.append(f"- {_meta_line(it)} {_one(it.get('title'))}（{it.get('url')}）")
            text, title = _one(it.get("text")), _one(it.get("title"))
            if text and text != title and it.get("kind") in ("social", "podcast", "blog"):
                lines.append(f"  原文摘要：{text[:420]}")
            ft = _one(it.get("fulltext"))
            if ft and len(ft) > len(text):
                lines.append(f"  原文节选（可直接引用，须注明出处）：{ft[:560]}")
            if it.get("hn_url") and it.get("hn_url") != it.get("url"):
                lines.append(f"  HN 讨论串链接（引用网友评论时用这个）：{it.get('hn_url')}")
            for c in (it.get("top_comments") or [])[:6]:
                lines.append(f"  评论区高赞（网友观点，不是事实；用来判断大家在争什么）：{_one(c)[:260]}")
    return lines


def fmt_material(brief):
    L = [
        "【素材使用规则】推文原文、新闻标题、热榜话题、HN 标题与评论、官方原文节选、模型/仓库数据都是可用事实；",
        "标题和原文没有写出的细节、数字、因果一律不得脑补；网友评论只能作为“观点”引用。",
        "素材中没有出现的小节只是本次未纳入，不代表现实中没有；严禁写「VIP 一手雷达为空」「没有 X 推文」「官方没发声」之类断言。",
        "「评论区高赞」是网友原声样本：写之前先读，判断大家真正在争什么；没有评论样本就完全不提评论，不要编网友吵架。正文提网友时说“有网友说/有开发者吐槽”，来源放文末。",
        "正文硬规矩：不写“素材没说/没写/我不瞎猜/不确定/无法判断/待观察”；每个问句后面必须紧跟一句自答。",
        "",
    ]
    vips = brief.get("vip_signals") or []
    if vips:
        L.append("## 零、VIP 一手雷达（最先看：今天有没有知名企业家 / 头部公司 / 名博的一手发声？有就先做他们）")
        for v in vips:
            kind = KIND_LABEL.get(v.get("kind"), v.get("kind"))
            match = ("｜命中：" + "、".join(v.get("vip_match") or [])) if v.get("vip_match") else ""
            L.append(f"- [{kind}｜{v.get('source')}｜热度 {v.get('heat')}｜争议 {v.get('controversy')}{match}] "
                     f"{_one(v.get('title'))}（{v.get('url')}）")
            ft = _one(v.get("fulltext"))
            if ft:
                L.append(f"  原文节选（可直接引用其中原话/数字，须注明出处）：{ft[:560]}")
            else:
                txt = _one(v.get("text"))
                if txt and txt != _one(v.get("title")):
                    L.append(f"  摘要：{txt[:280]}")
        L.append("")
    builders = brief.get("builders") or []
    total = sum(len(b.get("tweets", [])) for b in builders)
    if builders and total:
        L.append(f"## 一、X 推文素材（{len(builders)} 个账号 / 共 {total} 条；按互动量从高到低）")
        for i, b in enumerate(builders, 1):
            L.append(f"{i}. {b.get('name')}（@{b.get('handle')}）")
            for t in b.get("tweets", []):
                L.append(f"   - [{t.get('likes', 0)}/{t.get('retweets', 0)}/{t.get('replies', 0)}] "
                         f"{_one(t.get('text'))}（{t.get('url')}）")
        L.append("")
    pods = brief.get("podcasts") or []
    if pods:
        L.append("## 二、播客新节目（只看话题，不要逐句引用或复述）")
        for p in pods:
            L.append(f"- 节目：{p.get('name')}｜标题：{p.get('title')}｜发布：{p.get('publishedAt')}｜"
                     f"链接：{p.get('url')}｜转录稿总长 {p.get('transcriptChars')} 字符")
            L.append(f"  节选：{_one(p.get('transcriptHead'))[:600]}")
        L.append("")
    blogs = brief.get("blogs") or []
    if blogs:
        L.append("## 三、官方博客新文章")
        for b in blogs:
            L.append(f"- {b.get('name')}｜{b.get('title')}｜{b.get('publishedAt')}｜{b.get('url')}")
            L.append(f"  节选：{_one(b.get('contentHead'))[:400]}")
        L.append("")
    L.append("## 四、跨平台热点与争议事件（先读这一节：它决定“讲哪件事、情绪从哪来”）")
    L.append("事件热度综合了单条热度、跨平台共振、条目数量和争议度；事件 1 通常最值得做主线。")
    L += fmt_events(brief.get("events", []))
    L.append("")
    singles = brief.get("extra_signals") or []
    if singles:
        L.append("## 五、其他高热单条信号（可作辅助素材或备选主线）")
        for s in singles:
            L.append(f"- {_meta_line(s)} {_one(s.get('title'))}（{s.get('url')}）")
        L.append("")
    status = brief.get("sourceStatus") or {}
    if status:
        L.append("## 五之二、数据源状态（供参考，不要念进文案）")
        L.append("- " + "；".join(f"{k}: {'ok ' + str(v.get('count')) if v.get('ok') else '失败'}" for k, v in status.items()))
    while L and L[-1] == "":
        L.pop()
    return "\n".join(L)


def render_prompt(brief, cfg, template, profile="daily"):
    common = SKILL_DIR / "prompts" / "_common.md"
    if common.exists():
        template = common.read_text(encoding="utf-8").rstrip() + "\n\n" + template
    prof = cfg.get("profiles", {}).get(profile, {})
    cmin, cmax = prof.get("char_range", [350, 420])
    material = fmt_material(brief)
    prompt = (template.replace("{{DATE}}", brief["date"]).replace("{{WEEKDAY}}", brief["weekday"])
              .replace("{{DURATION}}", str(prof.get("duration_seconds", 90)))
              .replace("{{CHAR_MIN}}", str(cmin)).replace("{{CHAR_MAX}}", str(cmax))
              .replace("{{RATE}}", str(cfg.get("chars_per_second", 4.4))).replace("{{MATERIAL}}", material))
    return prompt, material


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="Render prompt from brief.json")
    ap.add_argument("--brief", required=True)
    ap.add_argument("--profile", default="daily", choices=["daily", "flash"])
    ap.add_argument("--config", default=str(SKILL_DIR / "config.json"))
    a = ap.parse_args(argv)
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    bp = Path(a.brief)
    brief = json.loads(bp.read_text(encoding="utf-8"))
    tpl = (SKILL_DIR / cfg["profiles"][a.profile]["prompt_template"]).read_text(encoding="utf-8")
    prompt, material = render_prompt(brief, cfg, tpl, a.profile)
    p_path, m_path = bp.parent / f"prompt-{a.profile}.md", bp.parent / f"material-{a.profile}.md"
    p_path.write_text(prompt, encoding="utf-8")
    m_path.write_text(material, encoding="utf-8")
    print(json.dumps({"ok": True, "prompt": str(p_path), "material": str(m_path), "promptChars": len(prompt)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
