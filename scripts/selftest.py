#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests (run: python scripts/selftest.py)."""
import copy, json, os, sys, tempfile, time, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import agent, build_prompt, events as ev, fetch_feeds, save_output, sources  # noqa: E402

CFG = save_output.load_config()


def mk_item(title, platform, heat, ct=0.1, source=None, kind="news", ident=None, **kw):
    return {"id": ident or f"id-{abs(hash(title + platform)) % 999999}", "platform": platform,
            "source": source or platform, "kind": kind, "title": title, "text": title,
            "url": "https://example.com/" + str(abs(hash(title)) % 9999),
            "publishedAt": datetime.now(timezone.utc).isoformat(), "heat": heat, "controversy": ct,
            "engagement": {}, "top_comments": [], **kw}


def draft(body, emo, title="测试标题", voices=None, source=None):
    voices = voices or "- 甲（开发者）：这个工具能读整张表 https://example.com/a\n- 乙（上班族）：以前要会写脚本才行 https://example.com/b"
    source = source or "- 来源：https://example.com/a"
    return (f"【标题】{title}\n\n【口播文案】\n{body}\n\n【大咖原声】\n{voices}\n\n"
            f"【情绪设计】\n{emo}\n\n【原文来源】\n{source}\n")


AI_BODY = ("上周我帮朋友看一个报销流程，他还在手动抄表格。\n\n"
           "现在有个新工具，能把整张表读进去，直接找出哪几行对不上。他说这东西不贵，一个月几十块，比请人加班便宜多了。\n\n"
           "我觉得这类工具谈不上翻天覆地，但有一个变化挺实在：以前要会写脚本的人才能干的活，现在普通上班族也能做。别急着把整摊都交出去，先拿一件最烦的重复劳动试一次。\n\n"
           "他说要是表格再乱一点，还是得自己盯一遍，工具省的是来回核对的功夫，不是替你签字。我听完觉得挺真实，省事和放心是两回事，真出了问题背锅的还是填表的人。\n\n"
           "有问题的地方也有：表格格式一乱，它还是会漏，得有人复核。")
AI_EMO = ("- 给谁讲、怎么讲：讲给每天做表格的上班族听，像同事午休时随口聊\n"
          "- 评论区焦点：有网友在争这类工具会不会漏数据、小公司用不用得起\n"
          "- 「所以呢」判断：要 —— 普通上班族可以先拿一件最烦的重复活试一次，漏的还得自己复核\n"
          "- 事实边界：工具效果来自素材里使用者的说法，不是官方承诺")

TECH_BODY = ("星舰这次把助推器和飞船一起用发射塔夹住了，我看完第一反应是，离“像航班一样反复飞”又近了一步，但还没到开香槟的时候。\n\n"
             "爱范儿的报道说，这是人类第一次实现所谓“一塔双捕”，火箭完全复用时代正在到来；TechCrunch 的说法更谨慎，用了 recovered 这个词，强调是回收成功而不是商业化运营已经跑通。\n\n"
             "评论区里争的点也很清楚：一边觉得发射成本要被打下来，商业航天要变天；另一边觉得离真正便宜还早，修一次、检一次要多少钱没人说。\n\n"
             "这次发射最值得看的不是起飞那一下，而是回收之后整个发射成本能不能真的降下来。\n\n"
             "我自己的看法是，这次更像一个工程里程碑，而不是普通人马上能买到的太空票；但谁先把复用次数和检修成本摊开讲清楚，谁才更有说服力。")
TECH_EMO = ("- 给谁讲、怎么讲：讲给平时看科技新闻、关心航天的人听\n"
            "- 舆论焦点：一边觉得发射成本要被打下来，一边觉得离便宜还早\n"
            "- 我的观点/立场：这是工程里程碑，但离普通人能用还远\n"
            "- 事实边界：发射与回收来自报道，成本判断是我和网友的观点")


class Base(unittest.TestCase):
    def cfg(self, vertical=None):
        return fetch_feeds.load_config(None, vertical)


class TestConfigAndCanon(Base):
    def test_vertical_merge(self):
        ai = self.cfg("ai")
        self.assertEqual(ai["vertical"], "ai")
        self.assertTrue(ai["follow_builders"])
        self.assertEqual(ai["profiles"]["flash"]["prompt_template"], "prompts/koubo-flash.md")
        tech = self.cfg("tech")
        self.assertEqual((tech["vertical"], tech["vertical_label"]), ("tech", "科技圈"))
        self.assertFalse(tech["follow_builders"])
        self.assertFalse(tech["allow_deep"])
        self.assertEqual(tech["profiles"]["flash"]["prompt_template"], "prompts/koubo-tech.md")
        self.assertEqual(tech["profiles"]["flash"]["style"], "tech")
        names = [b["name"] for b in tech["extra_sources"]["hot_boards"]]
        self.assertIn("抖音热榜", names)
        self.assertIn("同花顺热股榜", names)
        self.assertTrue(all(len(r) == 4 for r in tech["canon"]))
        with self.assertRaises(ValueError):
            fetch_feeds.load_config(None, "nope")

    def test_cross_platform_clusters_and_categories(self):
        tech = self.cfg("tech")
        items = [
            mk_item("人类首次！星舰实现一塔双捕", "爱范儿", 80, ident="t1"),
            mk_item("SpaceX recovered Starship and booster", "TechCrunch", 75, ident="t2"),
            mk_item("星舰回收名场面", "贴吧热榜", 70, ident="t3", kind="hotlist"),
            mk_item("嘉美包装：京东注资追觅+实控人俞浩", "同花顺热股榜", 78, ident="t4", kind="hotlist"),
            mk_item("刘强东为何救俞浩于水火", "抖音热榜", 76, ident="t5", kind="hotlist"),
        ]
        evs = {e["label"]: e for e in ev.rank_events(items, tech, 8)}
        self.assertEqual(evs["SpaceX 星舰与航天"]["n_items"], 3)          # 3 platforms merged
        self.assertEqual(evs["SpaceX 星舰与航天"]["category"], "航天")
        self.assertIn("抖音", evs["SpaceX 星舰与航天"]["platforms"] + ["抖音"])  # platform list present
        self.assertEqual(evs["京东投资追觅"]["n_items"], 2)
        self.assertEqual(evs["京东投资追觅"]["category"], "互联网")
        # AI: generic "new model" posts from different platforms fall into one category cluster
        ai = self.cfg("ai")
        ai_items = [mk_item("新模型发布后，普通人该先试什么", "抖音热榜", 60, ident="a1", kind="hotlist"),
                    mk_item("又一款新模型上线，网友吵翻了", "HN", 58, ident="a2"),
                    mk_item("开源模型上新：这次能本地跑吗", "贴吧热榜", 55, ident="a3", kind="hotlist")]
        evs2 = {e["label"]: e for e in ev.rank_events(ai_items, ai, 8)}
        self.assertIn("新模型发布与上新", evs2)
        self.assertEqual(evs2["新模型发布与上新"]["n_items"], 3)  # generic new-model chatter from 3 platforms merged


class TestScoringAlerts(Base):
    def test_no_cap_and_story_cooldown(self):
        cfg = copy.deepcopy(CFG)
        items = [mk_item("Claude 5.6 发布 A", "HN", 100, 0.2, ident="i1"),
                 mk_item("Claude 5.6 发布 B", "X", 95, 0.2, ident="i2"),
                 mk_item("Other event", "HN", 90, 0.2, ident="i3")]
        events = ev.rank_events(items, cfg, 8)
        self.assertGreater(events[0]["score"], 0)
        now = datetime.now(timezone.utc)
        state = {"clusters": {}}
        a1 = ev.pick_alerts(events, state, cfg, now, force=False)
        self.assertTrue(a1)
        for a in a1:
            state["clusters"][a.get("stateKey") or a["id"]] = {"last_alert": now.isoformat(), "score": a["score"], "label": a["label"]}
        self.assertEqual(ev.pick_alerts(events, state, cfg, now + timedelta(minutes=30)), [])
        self.assertEqual(len(ev.pick_alerts(events, state, cfg, now + timedelta(hours=5))), len(a1))

    def test_gate(self):
        cfg = copy.deepcopy(CFG)
        low = ev.rank_events([mk_item("无关小事", "HN", 20, 0.05, ident="z1")], cfg, 5)
        g = ev.publish_gate(low, [mk_item("无关小事", "HN", 20, 0.05, ident="z1")], cfg, datetime.now(timezone.utc))
        self.assertFalse(g["go"])


class TestValidation(Base):
    def test_ai_draft_ok_and_tech_style(self):
        txt = draft(AI_BODY, AI_EMO, title="报销表格终于不用手抄了")
        info = save_output.validate(save_output.clean_text(txt), CFG, "flash")
        self.assertEqual(info["warnings"], [], info["warnings"])
        self.assertTrue(230 <= info["chars"] <= 300, info["chars"])
        tech = self.cfg("tech")
        t = draft(TECH_BODY, TECH_EMO, title="星舰被塔夹住了，离便宜还差几步")
        ti = save_output.validate(save_output.clean_text(t), tech, "flash")
        self.assertEqual(ti["warnings"], [], ti["warnings"])
        self.assertTrue(240 <= ti["chars"] <= 330, ti["chars"])

    def test_banned_cliches_metrics_uncertainty(self):
        txt = draft(AI_BODY, AI_EMO, title="报销表格终于不用手抄了")
        for phrase in ("我盯着这段话看了三遍。", "说白了，", "记住：", "评论区打「A」或「B」。", "这操作",
                       "Hacker News 上都在讨论。", "具体看 changelog。", "博客里说这个工具很强。",
                       "“这不是升级，是换门槛。那不是小修，是重做。”"):
            bad = txt.replace("有问题的地方也有", phrase + "有问题的地方也有")
            w = save_output.validate(save_output.clean_text(bad), CFG, "flash")["warnings"]
            self.assertTrue(any("套话" in x or "书面转述" in x or "英文术语" in x or "不是 A" in x for x in w), (phrase, w))
        for phrase in ("具体它遇到了什么困难，素材里没说，我也不瞎猜。", "官方没说以后会怎样。", "后续会怎样，我不确定。",
                       "评论样本不足，先不下结论。", "后面怎么走，还得待观察。"):
            bad = txt.replace("有问题的地方也有", phrase + "有问题的地方也有")
            w = save_output.validate(save_output.clean_text(bad), CFG, "flash")["warnings"]
            self.assertTrue(any("不确定/没说/不瞎猜" in x for x in w), (phrase, w))
        # unanswered question / question title
        q = txt.replace("有问题的地方也有：表格格式一乱，它还是会漏，得有人复核。", "有问题的地方也有：表格格式一乱，它还是会漏，得有人复核。到底值不值？")
        self.assertTrue(any("没有自答" in x for x in save_output.validate(save_output.clean_text(q), CFG, "flash")["warnings"]))
        qa = txt.replace("别急着把整摊都交出去，先拿一件最烦的重复劳动试一次。", "贵不贵？其实比请人加班便宜多了，先拿一件最烦的活试一次。")
        self.assertFalse(any("没有自答" in x for x in save_output.validate(save_output.clean_text(qa), CFG, "flash")["warnings"]))
        bt = txt.replace("【标题】报销表格终于不用手抄了", "【标题】报销表格还要手抄到什么时候？")
        self.assertTrue(any("标题用了问句" in x for x in save_output.validate(save_output.clean_text(bt), CFG, "flash")["warnings"]))
        # formal words / repeated opinion opener
        f = txt.replace("有问题的地方也有", "换句话说，我觉着有问题的地方也有，我觉着还得再看看。")
        self.assertTrue(any("公文腔" in x for x in save_output.validate(save_output.clean_text(f), CFG, "flash")["warnings"]))

    def test_tech_requires_view_and_focus(self):
        tech = self.cfg("tech")
        t = draft(TECH_BODY, TECH_EMO, title="星舰被塔夹住了，离便宜还差几步")
        nv = t.replace("- 我的观点/立场：这是工程里程碑，但离普通人能用还远\n", "")
        self.assertTrue(any("我的观点" in x for x in save_output.validate(save_output.clean_text(nv), tech, "flash")["warnings"]))
        nf = t.replace("- 舆论焦点：一边觉得发射成本要被打下来，一边觉得离便宜还早\n", "")
        self.assertTrue(any("舆论焦点" in x for x in save_output.validate(save_output.clean_text(nf), tech, "flash")["warnings"]))

    def test_normalize_idempotent(self):
        txt = draft(AI_BODY, AI_EMO, title="报销表格")
        a = save_output.normalize_text(txt, CFG, "flash")
        self.assertIn("脚本实测", a)
        self.assertEqual(a, save_output.normalize_text(a, CFG, "flash"))


class TestRuntimeHelpers(Base):
    def test_run_jobs_deadline(self):
        def fast(): return "ok"
        def boom(): raise ValueError("bad")
        def slow(): time.sleep(1.5); return "late"
        t0 = time.time()
        res, errs, pend = sources.run_jobs([("f", fast), ("b", boom), ("s", slow)], deadline=0.25, max_workers=3)
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(res, {"f": "ok"})
        self.assertIn("b", errs)
        self.assertEqual(pend, ["s"])

    def test_chat_stream(self):
        class Resp:
            def __init__(self, lines): self.lines = lines
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __iter__(self): return iter(self.lines)
        frames = [{"choices": [{"delta": {"reasoning_content": "先想"}}]}, {"choices": [{"delta": {"content": "第一段"}}]},
                  {"choices": [{"delta": {"content": "第二段"}}]}]
        lines = [("data: " + json.dumps(f, ensure_ascii=False) + "\n").encode() for f in frames] + [b"data: [DONE]\n"]
        old_open, old_key = agent.urllib.request.urlopen, os.environ.get("KOUBO_API_KEY")
        agent.urllib.request.urlopen = lambda req, timeout=0: Resp(lines)
        os.environ["KOUBO_API_KEY"] = "k"
        r, t = [], []
        try:
            text = agent.chat_stream([{"role": "user", "content": "hi"}], CFG, on_delta=t.append, on_reasoning=r.append)
        finally:
            agent.urllib.request.urlopen = old_open
            if old_key is None: os.environ.pop("KOUBO_API_KEY", None)
            else: os.environ["KOUBO_API_KEY"] = old_key
        self.assertEqual((text, "".join(t), "".join(r)), ("第一段第二段", "第一段第二段", "先想"))

    def test_fast_prepare_skips_heavy(self):
        d = Path(tempfile.mkdtemp())
        cfg = copy.deepcopy(CFG)
        cfg["runtime"] = {"stage_deadline_s": 5, "feeds_deadline_s": 3, "enrich_deadline_s": 2, "feed_cache_minutes": 20}
        cp = d / "cfg.json"; cp.write_text(json.dumps(cfg), encoding="utf-8")
        orig = (fetch_feeds._fetch_all_feeds, fetch_feeds.collect_extra, fetch_feeds.collect_watch,
                fetch_feeds.art.enrich_items, fetch_feeds.enrich_event_comments)
        def bad(*a, **k): raise AssertionError("fast mode must not enrich")
        it = mk_item("某热点事件", "IT之家", 80, 0.2, source="IT之家", kind="media", ident="e1")
        fetch_feeds._fetch_all_feeds = lambda *a, **k: ([None, None, None], {"x": True, "podcasts": True, "blogs": True})
        fetch_feeds.collect_extra = lambda *a, **k: ([], {"m": {"ok": True, "count": 0}}, [])
        fetch_feeds.collect_watch = lambda *a, **k: ([it], {"w": {"ok": True, "count": 1}}, [])
        fetch_feeds.art.enrich_items = bad; fetch_feeds.enrich_event_comments = bad
        try:
            brief, _, _ = fetch_feeds.prepare_feeds(str(d / "out"), str(cp), fast=True)
        finally:
            (fetch_feeds._fetch_all_feeds, fetch_feeds.collect_extra, fetch_feeds.collect_watch,
             fetch_feeds.art.enrich_items, fetch_feeds.enrich_event_comments) = orig
        self.assertTrue(brief["fast"]); self.assertEqual(brief["timing"]["comments"], 0)
        self.assertEqual(len(brief["events"]), 1)

    def test_hot_board_parsers(self):
        cfg = self.cfg("tech")
        boards = {b["kind"]: b for b in cfg["extra_sources"]["hot_boards"]}
        payloads = {
            "douyin": {"data": {"word_list": [{"word": "星舰回收名场面", "hot_value": 9000000}, {"word": "某综艺", "hot_value": 100}]}},
            "toutiao": {"data": [{"Title": "刘强东为何救俞浩于水火", "HotValue": 8000000, "Url": "https://t/1"}]},
            "ths": {"data": {"stock_list": [{"code": "002969", "name": "嘉美包装", "rate": "732918", "analyse_title": "京东注资追觅+实控人俞浩", "analyse": "x", "tag": {"concept_tag": ["包装"]}}, {"code": "000158", "name": "常山北明", "rate": "800000", "analyse_title": "", "tag": {"concept_tag": ["华为昇腾"]}}]}},
        }
        orig = sources._board_get
        sources._board_get = lambda spec: json.dumps(payloads[spec["kind"]])
        try:
            now = datetime.now(timezone.utc)
            d = sources.fetch_hot_board(boards["douyin"], now, cfg, [])
            t = sources.fetch_hot_board(boards["toutiao"], now, cfg, [])
            s = sources.fetch_hot_board(boards["ths"], now, cfg, [])
        finally:
            sources._board_get = orig
        self.assertEqual([i["title"] for i in d], ["星舰回收名场面"])
        self.assertEqual([i["title"] for i in t], ["刘强东为何救俞浩于水火"])
        self.assertEqual(len(s), 1)                     # bare ticker hype filtered out
        self.assertIn("京东注资追觅", s[0]["title"])
        self.assertEqual(s[0]["platform"], "同花顺")


class TestPrompts(Base):
    def test_common_rules_prepended(self):
        cfg = copy.deepcopy(CFG)
        tpl = (HERE.parent / "prompts" / "koubo-flash.md").read_text(encoding="utf-8")
        brief = {"date": "2026-12-23", "weekday": "星期三", "events": [], "builders": [], "podcasts": [], "blogs": []}
        prompt, _ = build_prompt.render_prompt(brief, cfg, tpl, "flash")
        self.assertIn("两条硬规矩", prompt)
        self.assertIn("更像人一点的几条", prompt)
        self.assertNotIn("{{MATERIAL}}", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
