#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-stop CLI: --prepare | --llm | --save FILE [--profile daily|flash] [--hhmm HHMM] [--vertical ai|tech]."""
import argparse, json, sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
SKILL_DIR = HERE.parent
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))
import agent, build_prompt, fetch_feeds, save_output  # noqa: E402


def prepare(out_dir, vertical=None):
    cfg = fetch_feeds.load_config(None, vertical)
    brief, day_dir, out = fetch_feeds.prepare_feeds(out_dir, vertical=vertical)
    prof = cfg["profiles"].get("daily") or cfg["profiles"]["flash"]
    template = (SKILL_DIR / prof["prompt_template"]).read_text(encoding="utf-8")
    prompt, material = build_prompt.render_prompt(brief, cfg, template, "daily" if "daily" in cfg["profiles"] else "flash")
    pp = day_dir / "prompt-daily.md"
    pp.write_text(prompt, encoding="utf-8")
    (day_dir / "material-daily.md").write_text(material, encoding="utf-8")
    return {"ok": True, "date": brief["date"], "weekday": brief["weekday"], "outDir": str(out),
            "brief": str(day_dir / "brief.json"), "prompt": str(pp), "material": str(day_dir / "material-daily.md"),
            "stats": brief["stats"], "feeds": brief["feeds"], "sourceStatus": brief.get("sourceStatus", {}),
            "topEvents": [{k: e.get(k) for k in ("id", "label", "score", "level", "controversy", "platforms", "n_items", "category")} for e in brief.get("events", [])[:6]],
            "gate": brief.get("gate", {}), "vipSignals": brief.get("vip_signals", [])[:6], "warnings": brief["warnings"]}


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(Path.cwd() / "output" / "ai-koubo"))
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--save", metavar="FILE")
    ap.add_argument("--profile", default="daily", choices=["daily", "flash"])
    ap.add_argument("--hhmm", default=None)
    ap.add_argument("--date", default=None)
    ap.add_argument("--source", default="agent")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--vertical", default=None)
    a = ap.parse_args(argv)
    agent.load_dotenv()
    out = Path(a.out_dir).expanduser().resolve()
    if a.save:
        cfg = fetch_feeds.load_config(None, a.vertical)
        text = sys.stdin.read() if a.save == "-" else Path(a.save).read_text(encoding="utf-8")
        meta, day_file = save_output.save(text, out, a.date or datetime.now().astimezone().strftime("%Y-%m-%d"), cfg, a.source, a.profile, a.hhmm)
        print(json.dumps({"ok": True, "file": str(day_file), "meta": meta}, ensure_ascii=False, indent=2))
        return 2 if (a.strict and meta["warnings"]) else 0
    info = prepare(out, a.vertical)
    cfg = fetch_feeds.load_config(None, a.vertical)
    has_key = bool(agent.llm_settings(cfg)["api_key"])
    if a.llm or (not a.prepare and has_key):
        try:
            text = agent.chat([{"role": "user", "content": Path(info["prompt"]).read_text(encoding="utf-8")}], cfg)
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({**info, "ok": False, "mode": "llm", "error": str(exc)}, ensure_ascii=False, indent=2))
            return 1
        meta, day_file = save_output.save(text, out, info["date"], cfg, source="llm", profile=a.profile)
        info = {**info, "mode": "llm-saved", "file": str(day_file), "meta": meta}
    else:
        info = {**info, "mode": "prepare",
                "next": "完整读取 prompt 字段指向的 prompt-daily.md 并按其中要求写出文案，保存为草稿后用 run_daily.py --save <草稿> --out-dir <outDir> 校验落盘"}
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
