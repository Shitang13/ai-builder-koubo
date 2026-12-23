#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone agent runner: bring your own OpenAI-compatible LLM API, no WorkBuddy needed.

What it does in --mode auto (default):
  1. Pulls every source (follow-builders, HN, Google News, VIP radar, official feeds,
     YouTube, optional live X) and clusters hot events.
  2. Picks alerts (cooldown / escalation, VIP-first) -> for each alert: calls your LLM
     with the 60s flash prompt, validates, auto-fixes up to 2 rounds, saves to
     <out>/flash/<date>-<hhmm>.md.
  3. If there were no alerts but the heat gate passes -> writes the 90s deep script to
     <out>/<date>.md. If gate fails -> writes nothing (no forced daily quota).
  4. --loop --interval N keeps polling (default 600s). Use --dry-run to inspect without
     calling the LLM.

Env (or .env file next to this script) — only ONE key is needed:
  KOUBO_API_KEY   (or OPENAI_API_KEY)  DeepSeek API Key (required for real runs)
  KOUBO_BASE_URL  default https://api.deepseek.com  (any OpenAI-compatible gateway works)
  KOUBO_MODEL     default deepseek-chat
No X / Twitter credential is required; all sources are public and key-free.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_prompt  # noqa: E402
import events as ev  # noqa: E402
import fetch_feeds  # noqa: E402
import save_output  # noqa: E402

SKILL_DIR = HERE
DEFAULT_OUT_DIR = str(Path.cwd() / "output" / "ai-koubo")
WEEKDAYS = "一二三四五六日"


def _utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def load_dotenv():
    for candidate in (Path.cwd() / ".env", HERE / ".env", HERE.parent / ".env"):
        if candidate.exists():
            try:
                for line in candidate.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
            except Exception:
                pass


def llm_settings(cfg):
    llm = cfg.get("llm", {})
    return {
        "api_key": (os.environ.get("KOUBO_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip(),
        "base_url": (os.environ.get("KOUBO_BASE_URL") or llm.get("base_url") or "https://api.openai.com/v1").rstrip("/"),
        "model": (os.environ.get("KOUBO_MODEL") or llm.get("model") or "gpt-4o-mini").strip(),
        "temperature": float(os.environ.get("KOUBO_TEMPERATURE") or llm.get("temperature", 0.85)),
    }


def chat(messages, cfg, timeout=90, retries=4):
    s = llm_settings(cfg)
    if not s["api_key"]:
        raise RuntimeError("未设置 KOUBO_API_KEY（或 OPENAI_API_KEY），无法调用大模型")
    payload = {"model": s["model"], "temperature": s["temperature"], "messages": messages}
    data_bytes = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                s["base_url"] + "/chat/completions",
                data=data_bytes,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {s['api_key']}"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
            data = json.loads(body.decode("utf-8"))
            content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
            if not content or not str(content).strip():
                raise ValueError(f"LLM 返回空内容: {str(data)[:160]}")
            return content
        except Exception as exc:  # noqa: BLE001  (IncompleteRead, timeout, 429/5xx, bad JSON)
            last = exc
            if attempt < retries - 1:
                # short backoff: 502/429 blips from a flaky proxy recover within seconds
                time.sleep(min(6.0, 1.5 * (attempt + 1)))
    raise RuntimeError(f"LLM 调用失败（已重试 {retries} 次）：{type(last).__name__}: {str(last)[:120]}")


def chat_stream(messages, cfg, on_delta=None, timeout=180, retries=2, on_reasoning=None):
    """Stream an OpenAI-compatible chat completion, calling on_delta(piece) as tokens arrive.

    Reasoning models (e.g. deepseek-flash) stream `reasoning_content` first; when
    on_reasoning is provided those pieces are forwarded too, so the UI shows activity in
    ~1s instead of waiting ~30s for the first answer token.
    Retries only when nothing has been streamed yet (avoids duplicated text on flaky links).
    Returns the full text.
    """
    s = llm_settings(cfg)
    if not s["api_key"]:
        raise RuntimeError("未设置 KOUBO_API_KEY（或 OPENAI_API_KEY），无法调用大模型")
    payload = {"model": s["model"], "temperature": s["temperature"], "messages": messages, "stream": True}
    data_bytes = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(retries):
        emitted = []
        try:
            req = urllib.request.Request(
                s["base_url"] + "/chat/completions",
                data=data_bytes,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {s['api_key']}"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        obj = json.loads(chunk)
                    except Exception:
                        continue
                    delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                    think = delta.get("reasoning_content")
                    if think and on_reasoning:
                        on_reasoning(think)
                    piece = delta.get("content")
                    if piece:
                        emitted.append(piece)
                        if on_delta:
                            on_delta(piece)
            text = "".join(emitted)
            if not text.strip():
                raise ValueError("LLM 流式返回为空")
            return text
        except Exception as exc:  # noqa: BLE001
            last = exc
            if emitted:
                break  # partial text already sent to caller: don't duplicate on retry
            if attempt < retries - 1:
                time.sleep(min(4.0, 1.2 * (attempt + 1)))
    raise RuntimeError(f"LLM 流式调用失败：{type(last).__name__}: {str(last)[:120]}")


def write_with_retry(prompt, cfg, profile, retries=2):
    """Call the LLM, validate, and ask it to fix warnings up to `retries` times."""
    messages = [{"role": "user", "content": prompt}]
    text, warn = "", []
    for attempt in range(retries + 1):
        text = chat(messages, cfg)
        warn = save_output.validate(save_output.clean_text(text), cfg, profile)["warnings"]
        if not warn or attempt >= retries:
            break
        messages.append({"role": "assistant", "content": text})
        messages.append({
            "role": "user",
            "content": (
                "上面的稿子没有通过自动校验，问题如下：\n- " + "\n- ".join(warn) +
                "\n请只输出修正后的完整稿（保留原有五个标签与顺序：【标题】【口播文案】【大咖原声】【情绪设计】【原文来源】【制作备注】全部保留，不要解释），直接给全文。"
            ),
        })
    return text, warn


def _load_state(path):
    if path.exists():
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(st, dict) and isinstance(st.get("clusters"), dict):
                return st
        except Exception:
            pass
    return {"clusters": {}}


def _save_state(path, state, now):
    cutoff = now - timedelta(days=7)
    for cid in list(state["clusters"].keys()):
        try:
            if datetime.fromisoformat(state["clusters"][cid]["last_alert"]) < cutoff:
                state["clusters"].pop(cid, None)
        except Exception:
            state["clusters"].pop(cid, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def run_once(out_dir, mode="auto", force=False, dry_run=False, cfg_path=None, vertical=None):
    cfg = fetch_feeds.load_config(cfg_path, vertical)
    now = datetime.now().astimezone()
    hhmm = now.strftime("%H%M")
    brief, day_dir, out = fetch_feeds.prepare_feeds(out_dir, cfg_path, vertical=vertical)
    events = brief.get("events", [])
    gate = brief.get("gate", {})
    state_path = out / "state" / "monitor-state.json"
    state = _load_state(state_path)
    alerts = ev.pick_alerts(events, state, cfg, now, force=force)

    summary = {
        "ok": True,
        "mode": mode,
        "vertical": cfg.get("vertical", "ai"),
        "verticalLabel": cfg.get("vertical_label") or cfg.get("verticalLabel") or "AI 圈",
        "at": now.isoformat(timespec="seconds"),
        "date": brief["date"],
        "hhmm": hhmm,
        "gate": gate,
        "alertCount": len(alerts),
        "alerts": [{"label": a["label"], "level": a["level"], "score": a["score"], "category": a.get("category", "综合")} for a in alerts],
        "saved": [],
        "skipped": [],
        "timing": brief.get("timing", {}),
        "x_live": brief.get("sourceStatus", {}).get("x_live", {}),
        "warnings": list(brief.get("warnings", [])),
    }
    if dry_run:
        summary["dryRun"] = True
        summary["topEvents"] = [
            {
                "label": e["label"], "score": e["score"], "level": e["level"], "category": e.get("category", "综合"),
                "platforms": e.get("platforms", []), "controversy": e.get("controversy"),
                "n_items": e.get("n_items"), "story": e.get("story"),
                "items": [
                    {"title": it.get("title"), "source": it.get("source"),
                     "url": it.get("url"), "comments": len(it.get("top_comments") or [])}
                    for it in e.get("items", [])[:4]
                ],
            }
            for e in events[: int(cfg.get("selection", {}).get("events_top", 8))]
        ]
        summary["vip"] = [v.get("title") for v in brief.get("vip_signals", [])[:5]]
        summary["stats"] = brief.get("stats", {})
        return summary

    mon_dir = out / ".cache" / "monitor" / brief["date"] / hhmm
    mon_dir.mkdir(parents=True, exist_ok=True)

    # ---- flash scripts for each alert ----
    if mode in ("auto", "flash") and alerts:
        prof = cfg["profiles"]["flash"]
        template = (SKILL_DIR / prof["prompt_template"]).read_text(encoding="utf-8")
        for idx, a in enumerate(alerts, 1):
            suffix = hhmm if len(alerts) == 1 else f"{hhmm}-{idx}"
            flash_brief = {
                "date": brief["date"], "weekday": f"星期{WEEKDAYS[now.weekday()]}",
                "builders": [], "podcasts": [], "blogs": [],
                "events": [a], "extra_signals": [],
                "vip_signals": brief.get("vip_signals", [])[:3],
                "sourceStatus": brief.get("sourceStatus", {}),
            }
            prompt, material = build_prompt.render_prompt(flash_brief, cfg, template, "flash")
            (mon_dir / f"prompt-{idx}.md").write_text(prompt, encoding="utf-8")
            (mon_dir / f"material-{idx}.md").write_text(material, encoding="utf-8")
            text, warn = write_with_retry(prompt, cfg, "flash")
            (mon_dir / f"draft-{idx}.md").write_text(text, encoding="utf-8")
            meta, day_file = save_output.save(text, out, brief["date"], cfg, source="llm", profile="flash", hhmm=suffix)
            summary["saved"].append({"kind": "flash", "file": str(day_file), "title": meta["title"], "chars": meta["chars"], "warnings": len(meta["warnings"])})
            state["clusters"][a.get("stateKey") or a["id"]] = {"last_alert": now.isoformat(timespec="seconds"), "score": a["score"], "label": a["label"]}
        _save_state(state_path, state, now)

    # ---- 90s deep script: explicit --mode deep, or auto when no alerts & gate passes ----
    want_deep = mode == "deep" or (mode == "auto" and not alerts and gate.get("go"))
    if want_deep and not cfg.get("allow_deep", True):
        summary["skipped"].append({"kind": "deep", "reason": "该方向未启用 90 秒深聊（当前只出 60 秒快反）"})
        want_deep = False
    if want_deep:
        if not gate.get("go"):
            summary["skipped"].append({"kind": "deep", "reason": "gate.go=false：" + "；".join(gate.get("reasons", []))})
        else:
            prof = cfg["profiles"]["daily"]
            template = (SKILL_DIR / prof["prompt_template"]).read_text(encoding="utf-8")
            prompt, material = build_prompt.render_prompt(brief, cfg, template, "daily")
            (day_dir / "prompt-daily.md").write_text(prompt, encoding="utf-8")
            (day_dir / "material-daily.md").write_text(material, encoding="utf-8")
            text, warn = write_with_retry(prompt, cfg, "daily")
            (day_dir / "draft-llm.md").write_text(text, encoding="utf-8")
            meta, day_file = save_output.save(text, out, brief["date"], cfg, source="llm", profile="daily")
            summary["saved"].append({"kind": "deep", "file": str(day_file), "title": meta["title"], "chars": meta["chars"], "warnings": len(meta["warnings"])})

    if not summary["saved"] and not summary["skipped"]:
        summary["skipped"].append({"kind": "all", "reason": "无警报且未触发 90 秒深聊（保持安静）"})
    try:
        with open(out / "agent.log", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return summary


def main(argv=None):
    _utf8()
    load_dotenv()
    ap = argparse.ArgumentParser(description="Standalone koubo agent (bring your own LLM API)")
    ap.add_argument("--out-dir", default=None,
                    help="输出目录；默认 output/ai-koubo（AI 圈）或 output/tech-koubo（科技圈）")
    ap.add_argument("--vertical", default=None, choices=["ai", "tech"],
                    help="内容方向：ai（AI 圈，默认）或 tech（科技圈：航天/汽车/芯片/消费电子/商业热点）")
    ap.add_argument("--mode", default="auto", choices=["auto", "flash", "deep"])
    ap.add_argument("--force", action="store_true", help="忽略冷却，把所有达标事件都当新警报")
    ap.add_argument("--dry-run", action="store_true", help="只抓取并显示门控/警报，不调用大模型")
    ap.add_argument("--loop", action="store_true", help="常驻循环运行（配合 --interval）")
    ap.add_argument("--interval", type=int, default=600, help="循环间隔秒数，默认 600")
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)

    cfg = fetch_feeds.load_config(args.config, args.vertical)
    out_dir = args.out_dir
    if not out_dir:
        sub = cfg.get("out_subdir") or ("ai-koubo" if cfg.get("vertical", "ai") == "ai" else f"{cfg.get('vertical')}-koubo")
        out_dir = str(Path.cwd() / "output" / sub)
    if not args.dry_run and not llm_settings(cfg)["api_key"]:
        print(json.dumps({
            "ok": False,
            "error": "未设置 DeepSeek API Key：把 .env.example 复制为 .env，填入 KOUBO_API_KEY 即可"
                     "（默认 https://api.deepseek.com / deepseek-chat；其他 OpenAI 兼容网关可改 KOUBO_BASE_URL、KOUBO_MODEL）",
        }, ensure_ascii=False, indent=2))
        return 1

    if not args.loop:
        try:
            summary = run_once(out_dir, args.mode, args.force, args.dry_run, args.config, vertical=args.vertical)
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                "hint": "本轮未保存文案、未消耗警报冷却；若是网络/大模型临时失败，直接重跑即可",
            }, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary.get("ok") else 1

    print(json.dumps({"ok": True, "loop": True, "interval": args.interval, "outDir": out_dir,
                      "mode": args.mode, "vertical": cfg.get("vertical", "ai")}, ensure_ascii=False))
    while True:
        started = time.time()
        try:
            summary = run_once(out_dir, args.mode, args.force, args.dry_run, args.config, vertical=args.vertical)
            line = {
                "at": summary["at"],
                "vertical": summary.get("vertical", "ai"),
                "collectSeconds": (summary.get("timing") or {}).get("total"),
                "alerts": summary["alertCount"],
                "saved": len(summary["saved"]),
                "skipped": summary["skipped"],
                "warnings": len(summary.get("warnings", [])),
            }
            x = summary.get("x_live") or {}
            if x:  # only present when the optional X module is explicitly enabled
                line["x"] = {k: x[k] for k in ("ok", "count", "skipped", "cooldown", "retryAfter", "timedOut", "polled", "reason") if k in x}
            print(json.dumps(line, ensure_ascii=False))
        except KeyboardInterrupt:
            return 0
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        elapsed = time.time() - started
        time.sleep(max(30, args.interval - elapsed))  # keep a fixed ~interval cadence


if __name__ == "__main__":
    sys.exit(main())
