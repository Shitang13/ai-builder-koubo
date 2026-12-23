#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hot-event radar pass: write one flash prompt per alert; stay silent when no alert.
Usage: python monitor.py --once --out-dir <OUT> [--force] [--vertical ai|tech]"""
import argparse, json, sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import build_prompt, events as ev, fetch_feeds, save_output  # noqa: E402

SKILL_DIR = HERE.parent
WEEKDAYS = "一二三四五六日"


def _load_state(path):
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(st, dict) and isinstance(st.get("clusters"), dict):
            return st
    except Exception:
        pass
    return {"clusters": {}}


def _save_state(path, state, now):
    cutoff = now - timedelta(days=7)
    for cid in list(state["clusters"]):
        try:
            if datetime.fromisoformat(state["clusters"][cid]["last_alert"]) < cutoff:
                state["clusters"].pop(cid, None)
        except Exception:
            state["clusters"].pop(cid, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _alert(a):
    return {"id": a["id"], "label": a["label"], "level": a["level"], "score": a["score"],
            "max_heat": a["max_heat"], "controversy": a["controversy"], "platforms": a["platforms"],
            "sources": a["sources"][:6], "n_items": a["n_items"], "alert_reason": a.get("alert_reason", "new"),
            "category": a.get("category", "综合"),
            "top_items": [{k: i.get(k) for k in ("source", "platform", "title", "url", "heat", "controversy", "vip")}
                          for i in a.get("items", [])[:3]]}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--out-dir", default=str(Path.cwd() / "output" / "ai-koubo"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--vertical", default=None)
    args = ap.parse_args(argv)
    now = datetime.now().astimezone()
    cfg = fetch_feeds.load_config(None, args.vertical)
    brief, day_dir, out = fetch_feeds.prepare_feeds(Path(args.out_dir).expanduser().resolve(), vertical=args.vertical)
    events = brief.get("events", [])
    state_path = out / "state" / "monitor-state.json"
    state = _load_state(state_path)
    alerts = ev.pick_alerts(events, state, cfg, now, force=args.force)
    hhmm = now.strftime("%H%M")
    mon_dir = out / ".cache" / "monitor" / now.strftime("%Y-%m-%d") / hhmm
    mon_dir.mkdir(parents=True, exist_ok=True)
    flash_prompts = []
    if alerts:
        prof = cfg["profiles"]["flash"]
        template = (SKILL_DIR / prof["prompt_template"]).read_text(encoding="utf-8")
        for idx, a in enumerate(alerts, 1):
            suffix = hhmm if len(alerts) == 1 else f"{hhmm}-{idx}"
            fb = {"date": now.strftime("%Y-%m-%d"), "weekday": f"星期{WEEKDAYS[now.weekday()]}",
                  "builders": [], "podcasts": [], "blogs": [], "events": [a], "extra_signals": [],
                  "vip_signals": brief.get("vip_signals", [])[:3], "sourceStatus": brief.get("sourceStatus", {})}
            prompt, material = build_prompt.render_prompt(fb, cfg, template, "flash")
            pp = mon_dir / f"prompt-{idx}.md"
            pp.write_text(prompt, encoding="utf-8")
            (mon_dir / f"material-{idx}.md").write_text(material, encoding="utf-8")
            flash_prompts.append({"index": idx, "alertId": a["id"], "label": a["label"], "level": a["level"],
                                  "score": a["score"], "controversy": a["controversy"], "platforms": a["platforms"],
                                  "category": a.get("category", "综合"), "hhmm": suffix, "prompt": str(pp),
                                  "material": str(mon_dir / f"material-{idx}.md"),
                                  "draftSaveHint": f'写完后存为 {mon_dir}\\draft-{idx}.md，再运行：run_daily.py --save "{mon_dir}\\draft-{idx}.md" --profile flash --hhmm {suffix} --out-dir <OUT>'})
        for a in alerts:
            state["clusters"][a.get("stateKey") or a["id"]] = {"last_alert": now.isoformat(timespec="seconds"), "score": a["score"], "label": a["label"]}
        _save_state(state_path, state, now)
    top = [{"id": e["id"], "label": e["label"], "score": e["score"], "level": e["level"], "category": e.get("category", "综合"),
            "max_heat": e["max_heat"], "controversy": e["controversy"], "platforms": e["platforms"], "n_items": e["n_items"],
            "top_title": e["items"][0]["title"] if e.get("items") else ""} for e in events[:6]]
    result = {"ok": True, "generatedAt": now.isoformat(timespec="seconds"), "date": now.strftime("%Y-%m-%d"),
              "hhmm": hhmm, "counts": brief.get("stats", {}), "sourceStatus": brief.get("sourceStatus", {}),
              "warnings": brief.get("warnings", []), "gate": brief.get("gate", {}), "topEvents": top,
              "vipSignals": [{"source": v.get("source"), "kind": v.get("kind"), "title": v.get("title"),
                              "heat": v.get("heat"), "url": v.get("url")} for v in brief.get("vip_signals", [])[:5]],
              "alertCount": len(alerts), "alerts": [_alert(a) for a in alerts], "flashPrompts": flash_prompts,
              "instruction": "按 flashPrompts 逐个出稿：读取每个 prompt，写 60 秒快反文案，用 draftSaveHint 保存；若 alertCount 为 0，不要写稿，只回一句观察。"}
    (mon_dir / "events.json").write_text(json.dumps({**result, "fullAlerts": alerts}, ensure_ascii=False, indent=1), encoding="utf-8")
    mo = out / "monitor"
    mo.mkdir(parents=True, exist_ok=True)
    (mo / "latest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(mo / "history.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": result["generatedAt"], "alerts": [{"id": a["id"], "label": a["label"], "score": a["score"], "level": a["level"]} for a in alerts],
                             "top": [{"label": e["label"], "score": e["score"]} for e in top[:3]]}, ensure_ascii=False) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
