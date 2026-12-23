#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate / normalize / save a koubo script (profile: daily | flash)."""
import argparse, json, re, sys
from datetime import datetime
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[.\-'][A-Za-z0-9]+)*%?")
BANNED_OPENERS = ("大家好", "今天我们来聊聊", "最近", "家人们", "hello", "hi ", "哈喽")
REQUIRED_TAGS = ("【标题】", "【口播文案】", "【大咖原声】", "【情绪设计】", "【原文来源】")
FORMAL_WORDS = (
    "首先", "其次", "最后，", "第一，", "第二，", "一方面", "另一方面", "值得注意的是", "综上所述",
    "总体来看", "不难发现", "由此可见", "赋能", "抓手", "闭环", "生态位", "我的看法是", "我觉得吧",
    "更值得聊的是", "真正值得", "更值得盯", "说到底", "归根结底", "换句话说", "一句话", "换个角度看",
    "核心在于", "本质上", "更关键的是", "不难看出",
)
BANNED_AI_PATTERNS = (
    (r"看(?:了|着)?[^。！？\n]{0,10}三遍|读(?:了|着)?[^。！？\n]{0,10}三遍|盯[^。！？\n]{0,12}(?:三遍|两秒|三秒|半天)", "看三遍/盯屏幕式反应"),
    (r"愣(?:了)?[两二三几]?秒", "愣两秒式反应"),
    (r"你品品|细品|你细品", "你品品式口头禅"),
    (r"我直说|说白了|讲真|我跟你说|说句可能挨骂|好家伙", "我直说/说白了式口头禅"),
    (r"记住\s*[：:，,]", "「记住：」金句收尾"),
    (r"多数人以为", "「多数人以为…其实…」信息差模板"),
    (r"有人[^。！？\n]{0,8}(?:鼓掌|拍手|冷笑|睡不着)|有人[^。！？\n]{0,8}(?:连夜|已经)睡不着", "「有人鼓掌有人冷笑」对立开场"),
    (r"不装懂|样本太少|评论[^。！？\n]{0,8}(?:没拿|没收到|未拿到)", "「样本太少/不装懂」套话"),
    (r"吃肉|喝汤", "「吃肉喝汤」套话"),
    (r"你站哪边|评论区打|你们怎么看|你怎么看？", "「你站哪边/评论区打」口令式收尾"),
    (r"这波|这操作|这局|离谱", "油腻口头禅（这波/这操作/离谱）"),
    (r"钩子|看点一|第一层|底层逻辑|信息差|赛道|赋能|抓手|闭环", "策划/AI行业黑话"),
    (r"(?i)Hacker\s*News|\bHN\b", "HN 平台名（普通观众不熟，改成“国外技术论坛/有网友”）"),
    (r"(?:博客|文章|报道|帖子|推文|公众号)(?:里|中)(?:说|写|称|提到|讲)", "书面转述腔（如“博客里说”）；改成“他们自己公告里写的/官方发的/创始人发帖说”"),
    (r"(?i)changelog|benchmark", "英文术语未翻成人话（changelog→更新日志，benchmark→评测）"),
)
RAW_METRIC_PATTERNS = (
    re.compile(r"(?i)(?:hacker\s*news|\bhn\b|黑客新闻)[^。！？\n]{0,18}\d[\d,\.]*\s*分"),
    re.compile(r"\d[\d,\.]*\s*分\s*[，,、/]\s*\d[\d,\.]*\s*条评论"),
    re.compile(r"\d[\d,\.]*\s*条评论"),
    re.compile(r"\d[\d,\.]*\s*(?:个|次)?\s*(?:赞|点赞)"),
    re.compile(r"(?i)\b\d[\d,\.]*\s*(?:points?|upvotes?)\b"),
    re.compile(r"热度\s*\d[\d,\.]*"),
    re.compile(r"(?:点赞数|评论数|热度值)"),
)
UNCERTAINTY_PATTERNS = (
    (r"素材(?:里|中)?(?:没|未)(?:说|写|提|交代|提过|给出|讲)", "“素材没说”式免责声明"),
    (r"(?:公告|官方|报道|文章|原文|通报)(?:里|中)?(?:没|未)(?:说|写|提|交代|给出|讲)", "“官方/报道没说”式免责声明"),
    (r"不(?:瞎|乱|妄|胡)猜|不臆测|不敢(?:乱)?说|不敢猜|不乱讲", "“我不瞎猜”式表态"),
    (r"不确定|说不准|说不好|不好说|拿不准|没法判断|无法判断|无法确认|不得而知|难以判断|说不清楚", "不确定/无法判断式措辞"),
    (r"样本(?:不足|太少|不够|有限)|评论样本不足|没(?:有)?(?:拿|收)到(?:评论|样本)|没(?:有)?评论原声", "“样本不足/没拿到评论”式说明"),
    (r"待观察|静观其变|后续再看|只能等|看后续|等等看|过阵子再看", "“待观察/看后续”式空话"),
)
IMPACT_WORDS = (
    "工作", "上班", "饭碗", "工资", "钱包", "钱", "赚", "老板", "公司", "客户", "接单", "副业",
    "学生", "写代码", "程序员", "做PPT", "做 PPT", "设计", "文案", "省", "涨", "贵", "便宜",
    "成本", "门槛", "机会", "替代", "裁员", "效率", "时间", "免费", "额度", "限流", "封号", "报价", "活",
    "咱们", "日常", "普通人", "用户",
)
ANSWER_MARKERS = (
    "所以", "那对", "对你", "对咱们", "落到你", "落到咱们", "跟你", "跟你有关",
    "你能", "你可以", "你该", "你最好", "别急着", "先别", "值得你", "普通人", "咱们", "上班族",
)
Q_END_RE = re.compile(r"[？?]\s*$")
OPINION_OPEN_RE = re.compile(r"我觉(?:得|着)|我看下来|我自己看|依我看|要我说")


def split_sentences(body):
    segs = []
    for chunk in re.split(r"\n+", (body or "").replace("\r", "")):
        chunk = chunk.strip()
        if chunk:
            segs += [p.strip() for p in re.split(r"(?<=[。！？!?…])", chunk) if p.strip()]
    return segs


def unanswered_questions(body):
    """Every question sentence must be immediately followed by an answer (not another question)."""
    segs, bad = split_sentences(body), []
    for i, seg in enumerate(segs):
        if not Q_END_RE.search(seg):
            continue
        nxt = segs[i + 1] if i + 1 < len(segs) else ""
        if not nxt or Q_END_RE.search(nxt):
            bad.append(seg[-26:])
    return bad


def _utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def load_config(path=None):
    return json.loads(Path(path or SKILL_DIR / "config.json").read_text(encoding="utf-8"))


def clean_text(text):
    text = (text or "").strip()
    fence = re.match(r"^```[a-zA-Z]*\s*\n(.*)\n```\s*$", text, re.S)
    if fence:
        text = fence.group(1).strip()
    return text + "\n"


def extract_block(text, tag):
    m = re.search(re.escape(tag) + r"\s*(.*?)(?=\n\s*【|\Z)", text, re.S)
    return m.group(1).strip() if m else ""


def count_chars(text):
    return len(CJK_RE.findall(text)) + len(TOKEN_RE.findall(text))


def _first_hits(body, patterns):
    return [f"{desc}「{m.group(0)[:14]}」" for pat, desc in patterns if (m := re.search(pat, body))]


def validate(text, cfg, profile="daily"):
    warnings = []
    prof = cfg.get("profiles", {}).get(profile, {})
    style = prof.get("style", "")
    cmin, cmax = prof.get("char_range", [350, 420])
    duration = int(prof.get("duration_seconds", 90))
    rate = float(cfg.get("chars_per_second", 4.4))
    warnings += [f"缺少标签 {t}" for t in REQUIRED_TAGS if t not in text]

    title = extract_block(text, "【标题】").splitlines()[0].strip() if "【标题】" in text else ""
    if title and count_chars(title) > 24:
        warnings.append(f"标题偏长（{count_chars(title)} 字），建议不超过 20 字")
    if title and re.search(r"\d[\d,\.]*\s*(?:分|points?|赞|点赞|条评论)", title):
        warnings.append("标题用了分数/点赞/评论数（观众看不懂也不关心），改用影响/信息差/冲突")
    if title and Q_END_RE.search(title):
        warnings.append("标题用了问句（标题里没有自答）；改成陈述句")

    body = extract_block(text, "【口播文案】")
    chars = count_chars(body)
    if not body:
        warnings.append("未找到【口播文案】正文")
    else:
        if chars < cmin:
            warnings.append(f"正文有效字数 {chars}，低于下限 {cmin}，口播会偏短")
        if chars > cmax:
            warnings.append(f"正文有效字数 {chars}，超过上限 {cmax}，{duration} 秒念不完，请删减")
        for bad, desc in (("#", "井号/Markdown 标记"), ("**", "加粗符号"), ("http", "正文里出现链接"),
                          ("```", "代码块符号"), ("【", "方括号标签")):
            if bad in body:
                warnings.append(f"正文含{desc}（{bad}），口播稿正文应保持纯净")
        if re.search(r"(?m)^\s*[-*•]\s", body):
            warnings.append("正文含列表符号，口播稿应为连续口语段落")
        if body.lstrip().lower().startswith(BANNED_OPENERS):
            warnings.append("开头是寒暄/平铺开场白，前 3 秒必须有冲突、反差、数字或悬念")
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        if paras and count_chars(paras[0]) > 110:
            warnings.append(f"第一段太长（{count_chars(paras[0])} 字），开头几句内要让人知道你在说什么")
        for w in FORMAL_WORDS:
            if w in body:
                warnings.append(f"出现模板/公文腔用语「{w}」，改成日常说话的说法")
        if style != "tech" and not any(k in body for k in ("我", "你", "咱")):
            warnings.append("通篇没有“我/你/咱”，不像在跟人讲话")
        hits = _first_hits(body, BANNED_AI_PATTERNS)
        if hits:
            warnings.append("出现 AI 口播套话/固定套路：" + "；".join(hits[:6]) + "。请改成正常人自然说话")
        if len(re.findall(r"不是[^。！？\n]{1,20}[，,]\s*(?:而)?是", body)) >= 2:
            warnings.append("「不是 A，是 B」句式出现 ≥2 次，像模板；换平常说法，最多留一次")
        if len(OPINION_OPEN_RE.findall(body)) >= 2:
            warnings.append("“我觉着/我看下来/我自己看”出现 ≥2 次，像固定口头禅；换成具体判断或删掉一个")
        unc = _first_hits(body, UNCERTAINTY_PATTERNS)
        if unc:
            warnings.append("正文出现“不确定/没说/不瞎猜”式表述：" + "；".join(unc[:4])
                            + "。没依据就跳过不提，或转述素材里别人的观点并说明是谁说的")
        bad_q = unanswered_questions(body)
        if bad_q:
            warnings.append("正文有问句没有自答：「" + "」「".join(bad_q[:3])
                            + "」——问号下一句必须紧跟答案（不能还是问句），或改成陈述句")
        if any(rx.search(body) for rx in RAW_METRIC_PATTERNS):
            warnings.append("正文出现圈内热度数字/点赞数/评论数（如 HN 分数），观众不关心也不懂；只写对观众有意义的数字或直接说影响")
        if style != "tech" and not any(w in body for w in IMPACT_WORDS):
            warnings.append("正文没有讲到普通人的实际影响（工作/饭碗/花钱/时间/门槛/机会等），观众会觉得“跟我没关系”")

    voices = extract_block(text, "【大咖原声】")
    if "【大咖原声】" in text and "暂无" not in voices:
        vlines = [ln for ln in voices.splitlines() if ln.strip().startswith(("-", "•", "*"))]
        if len(vlines) < 2:
            warnings.append(f"【大咖原声】只有 {len(vlines)} 条，至少需要 2 条（人物+观点+链接）")
        if "http" not in voices:
            warnings.append("【大咖原声】缺少原文链接，每条原声都要能溯源")
        if "：" not in voices and ":" not in voices:
            warnings.append("【大咖原声】没有写出人物/观点结构（人物（身份）：观点 + 链接）")

    emo = extract_block(text, "【情绪设计】")
    if "【情绪设计】" in text:
        if not any(k in emo for k in ("事实边界", "事实", "边界")):
            warnings.append("【情绪设计】缺少「事实边界」（哪些是素材明说的，哪些是单方观点/推测，不能编）")
        focus = any(k in emo for k in ("评论区焦点", "评论焦点", "舆论焦点", "关注点", "大家在争", "大家在说"))
        if style == "tech":
            if not focus:
                warnings.append("【情绪设计】缺少「舆论焦点」（先写清大家在争什么/关注什么；没有样本就写样本不足）")
            if not re.search(r"(?m)^\s*[-•*]?\s*(?:我的)?(?:观点|立场|看法)[^：\n]{0,10}[：:]", emo):
                warnings.append("【情绪设计】缺少「我的观点/立场」（科技圈分支必须有自己的判断，可以跟主流唱反调但要有素材依据）")
        else:
            if not focus:
                warnings.append("【情绪设计】缺少「评论区焦点」（先写清大家在争什么/关注什么；没有样本就写样本不足）")
            m_so = re.search(r"「?所以呢」?\s*判断\s*[：:]\s*([^\n]*)", emo)
            if not m_so:
                warnings.append("【情绪设计】缺少「所以呢」判断（要 / 不要 + 理由；不是每篇都要回答）")
            else:
                verdict = m_so.group(1).strip()
                if verdict.startswith("要"):
                    rest = re.sub(r"^要\s*[—\-–:：,，]?", "", verdict).strip()
                    if count_chars(rest) < 8:
                        warnings.append("「所以呢」判断写了“要”，但没写出给观众的那句回答（落到具体的人与做法/判断）")
                    if body and not any(w in body for w in ANSWER_MARKERS):
                        warnings.append("「所以呢」判断为“要”，但正文里没有回答“所以呢”（用大白话点出对观众意味着什么/该怎么做）")

    source = extract_block(text, "【原文来源】")
    n_links = len(re.findall(r"https?://\S+", source))
    if "【原文来源】" in text and n_links == 0:
        warnings.append("【原文来源】里没有检测到链接，请从素材中补充原文链接")
    note_m = re.search(r"正文字数：\s*(?:约)?\s*(\d+)\s*字", text)
    if note_m and body and abs(int(note_m.group(1)) - chars) > 2:
        warnings.append(f"【制作备注】自报字数 {note_m.group(1)} 与实测 {chars} 不一致（由 normalize_text 自动回填）")
    return {"title": title, "profile": profile, "chars": chars, "estSeconds": int(round(chars / rate)),
            "targetSeconds": duration, "links": n_links, "warnings": warnings}


def normalize_text(text, cfg, profile="daily"):
    """Model metadata is unreliable: overwrite title line, word count and duration by code."""
    text = clean_text(text)
    m = re.search(r"【标题】[ \t]*\n+[ \t]*(\S[^\n]*)", text)
    if m:
        text = text[:m.start()] + "【标题】" + m.group(1).strip() + text[m.end():]
    text = re.sub(r"【口播文案】[ \t]*\n+", "【口播文案】\n", text)
    if not text.endswith("\n"):
        text += "\n"
    body = extract_block(text, "【口播文案】")
    chars = count_chars(body)
    rate = float(cfg.get("chars_per_second", 4.4))
    count_line = f"- 正文字数：{chars} 字（不含标点，脚本实测）"
    time_line = f"- 预计时长：约 {int(round(chars / rate))} 秒（按每秒 {rate} 字估算）"
    if "【制作备注】" not in text:
        return text.rstrip("\n") + f"\n\n【制作备注】\n{count_line}\n{time_line}\n"
    mm = re.search(r"(【制作备注】[ \t]*\n?)(.*?)(?=\n[ \t]*【|\Z)", text, re.S)
    if mm:
        block = mm.group(2)
        if re.search(r"^[ \t]*[-•]?[ \t]*正文字数.*$", block, re.M):
            block = re.sub(r"^[ \t]*[-•]?[ \t]*正文字数.*$", count_line, block, count=1, flags=re.M)
        else:
            block = "\n" + count_line + block
        if re.search(r"^[ \t]*[-•]?[ \t]*预计时长.*$", block, re.M):
            block = re.sub(r"^[ \t]*[-•]?[ \t]*预计时长.*$", time_line, block, count=1, flags=re.M)
        else:
            block = re.sub(re.escape(count_line), lambda _m: count_line + "\n" + time_line, block, count=1)
        text = text[:mm.start(2)] + (block if block.endswith("\n") else block + "\n") + text[mm.end(2):]
    return text


def save(text, out_dir, date_key, cfg, source="agent", profile="daily", hhmm=None):
    out = Path(out_dir).expanduser().resolve()
    if profile == "flash":
        target_dir = out / "flash"
        file_stem = f"{date_key}-{hhmm or datetime.now().astimezone().strftime('%H%M')}"
    else:
        target_dir, file_stem = out, date_key
    target_dir.mkdir(parents=True, exist_ok=True)
    text = normalize_text(text, cfg, profile)
    info = validate(text, cfg, profile)
    day_file = target_dir / f"{file_stem}.md"
    day_file.write_text(text, encoding="utf-8")
    if profile != "flash":
        (out / "latest.md").write_text(text, encoding="utf-8")
    meta = {"date": date_key, "profile": profile, "source": source,
            "savedAt": datetime.now().astimezone().isoformat(timespec="seconds"), **info, "file": str(day_file)}
    (target_dir / f"{file_stem}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    ip = target_dir / "index.json"
    try:
        index = json.loads(ip.read_text(encoding="utf-8")) if ip.exists() else []
    except Exception:
        index = []
    index = [e for e in index if isinstance(e, dict) and e.get("id") != file_stem
             and not (profile != "flash" and e.get("date") == date_key)]
    index.append({"id": file_stem, "date": date_key, "profile": profile, "title": info["title"],
                  "chars": info["chars"], "estSeconds": info["estSeconds"], "warnings": len(info["warnings"])})
    index.sort(key=lambda e: e.get("id", ""))
    ip.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta, day_file


def main(argv=None):
    _utf8_stdout()
    ap = argparse.ArgumentParser(description="Validate and save a koubo script")
    ap.add_argument("--out-dir", default=str(Path.cwd() / "output" / "ai-koubo"))
    ap.add_argument("--date", default=None)
    ap.add_argument("--profile", default="daily", choices=["daily", "flash"])
    ap.add_argument("--hhmm", default=None)
    ap.add_argument("--input", default="-")
    ap.add_argument("--source", default="manual")
    ap.add_argument("--strict", action="store_true")
    a = ap.parse_args(argv)
    text = sys.stdin.read() if a.input == "-" else Path(a.input).read_text(encoding="utf-8")
    date_key = a.date or datetime.now().astimezone().strftime("%Y-%m-%d")
    meta, day_file = save(text, a.out_dir, date_key, load_config(), a.source, a.profile, a.hhmm)
    print(json.dumps({"ok": not (a.strict and meta["warnings"]), "file": str(day_file), "meta": meta}, ensure_ascii=False, indent=2))
    return 2 if (a.strict and meta["warnings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
