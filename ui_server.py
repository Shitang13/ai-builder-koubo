#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live dashboard + streaming generator (stdlib only).
Run: python ui_server.py --port 8765 [--refresh-seconds 30] [--open]
SSE /api/stream?vertical=ai|tech ; /api/event?id= ; POST /api/generate {vertical,event_id,count} ;
POST /api/refresh ; GET /api/state ; GET /api/file?path="""
import argparse, copy, json, queue, sys, threading, time, urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import agent, articles as art, build_prompt, fetch_feeds, save_output, sources  # noqa: E402

VERTICALS = {"ai": {"label": "AI 圈", "subdir": "ai-koubo", "desc": "AI 模型 / 大咖动态 / 行业争议"},
             "tech": {"label": "科技圈", "subdir": "tech-koubo", "desc": "航天 / 汽车 / 芯片 / 消费电子 / 商业热点"}}
DEFAULT_OUTPUT_ROOT = str(Path.cwd() / "output")
REFRESH_SECONDS = 30.0
WEEKDAYS = "一二三四五六日"
ANGLES = ["从普通用户/消费者的实际处境切入", "从行业竞争和幕后利益关系切入", "从一个反常识、容易被忽略的争议点切入",
          "从价格、成本或门槛这笔账切入", "从接下来会怎样、谁该提前准备切入"]
STORE = {v: {"raw": None, "snapshot": None, "updated": 0.0, "refreshing": False, "error": None, "subs": set(),
             "gen": None, "wake": threading.Event(), "lock": threading.RLock(), "cycle_ms": None} for v in VERTICALS}


def out_dir(root, v): return Path(root) / VERTICALS[v]["subdir"]
def now_ts(): return time.time()


def summarize_brief(b):
    if not b:
        return None
    evs = []
    for e in b.get("events", []):
        items = [{"id": it.get("id"), "title": it.get("title"), "source": it.get("source"), "platform": it.get("platform"),
                  "url": it.get("url"), "hn_url": it.get("hn_url"), "heat": it.get("heat"),
                  "comments": len(it.get("top_comments") or []), "sample_comments": (it.get("top_comments") or [])[:2]}
                 for it in e.get("items", [])]
        evs.append({k: e.get(k) for k in ("id", "label", "score", "level", "controversy", "n_items", "platforms", "story", "category")}
                   | {"items": items[:6]})
    return {"date": b.get("date"), "preparedAt": b.get("preparedAt"), "vertical": b.get("vertical", "ai"),
            "verticalLabel": b.get("verticalLabel", "AI 圈"), "gate": b.get("gate", {}), "timing": b.get("timing", {}),
            "stats": b.get("stats", {}), "warnings": (b.get("warnings") or [])[:6], "warningCount": len(b.get("warnings") or []),
            "fast": bool(b.get("fast")), "events": evs}


def latest_brief(out):
    fs = sorted((out / ".cache").glob("????-??-??/brief.json"))
    if not fs:
        return None, 0.0
    try:
        return json.loads(fs[-1].read_text(encoding="utf-8")), fs[-1].stat().st_mtime
    except Exception:
        return None, 0.0


def list_scripts(out):
    rows = []
    for sub, prefix, dp in (("flash", "flash", "flash"), ("", "", "daily")):
        idx = out / sub / "index.json" if sub else out / "index.json"
        if not idx.exists():
            continue
        try:
            data = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:
            continue
        for e in data if isinstance(data, list) else []:
            if isinstance(e, dict) and e.get("id"):
                rel = f"{prefix}/{e['id']}.md" if prefix else f"{e['id']}.md"
                if (out / rel).exists():
                    rows.append({"id": e["id"], "title": e.get("title"), "date": e.get("date"), "chars": e.get("chars"),
                                 "estSeconds": e.get("estSeconds"), "warnings": e.get("warnings", 0),
                                 "profile": e.get("profile", dp), "path": rel})
    rows.sort(key=lambda r: (r.get("date") or "", r.get("id") or ""), reverse=True)
    return rows


def llm_status(v):
    try:
        s = agent.llm_settings(fetch_feeds.load_config(None, v))
        return {"ready": bool(s["api_key"]), "model": s["model"], "baseUrl": s["base_url"]}
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "error": str(exc)}


def public_job(job):
    if not job:
        return None
    return {"id": job["id"], "vertical": job["vertical"], "eventId": job.get("eventId"), "label": job.get("label"),
            "count": job["count"], "status": job["status"], "started": job["started"], "ended": job.get("ended"),
            "items": [{k: it.get(k) for k in ("i", "status", "chars", "warnings", "file", "title", "error", "started", "ended", "phase")}
                      for it in job["items"]]}


def payload(v, root):
    st = STORE[v]
    with st["lock"]:
        data = {"type": "snapshot", "vertical": v, "label": VERTICALS[v]["label"], "desc": VERTICALS[v]["desc"],
                "serverNow": now_ts(), "updated": st["updated"], "refreshing": st["refreshing"], "error": st["error"],
                "cycleMs": st["cycle_ms"], "outputDir": str(out_dir(root, v)), "llm": llm_status(v),
                "brief": st["snapshot"], "scripts": list_scripts(out_dir(root, v)), "job": public_job(st["gen"]),
                "refreshSeconds": REFRESH_SECONDS}
    return data


def sse_frame(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def broadcast(v, event, data):
    frame = sse_frame(event, data)
    for q in list(STORE[v]["subs"]):
        try:
            q.put_nowait(frame)
        except queue.Full:
            pass


def broadcast_snapshot(v, root): broadcast(v, "snapshot", payload(v, root))


def do_refresh(v, root, fast=True):
    st = STORE[v]
    if st["refreshing"]:
        return
    with st["lock"]:
        st["refreshing"] = True
    broadcast(v, "status", {"refreshing": True})
    t0 = time.time()
    try:
        brief, _, _ = fetch_feeds.prepare_feeds(str(out_dir(root, v)), vertical=v, fast=fast)
        with st["lock"]:
            st["raw"], st["snapshot"], st["updated"], st["error"] = brief, summarize_brief(brief), time.time(), None
    except Exception as exc:  # noqa: BLE001
        with st["lock"]:
            st["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    finally:
        with st["lock"]:
            st["refreshing"] = False
            st["cycle_ms"] = round((time.time() - t0) * 1000)
    broadcast_snapshot(v, root)


def load_disk(v, root):
    brief, mtime = latest_brief(out_dir(root, v))
    if brief:
        with STORE[v]["lock"]:
            STORE[v]["raw"], STORE[v]["snapshot"], STORE[v]["updated"] = brief, summarize_brief(brief), mtime or now_ts()


def worker(v, root, interval):
    load_disk(v, root)
    broadcast_snapshot(v, root)
    while True:
        do_refresh(v, root, fast=True)
        deadline = time.time() + max(5.0, interval)
        while time.time() < deadline:
            if STORE[v]["wake"].is_set():
                STORE[v]["wake"].clear()
                break
            time.sleep(0.25)


def ensure_event(v, root, event_id, dc=3.0, df=4.0):
    """Enrich ONE event on demand (comments + up to 2 full texts); returns event or None."""
    st = STORE[v]
    with st["lock"]:
        raw = st["raw"]
        base = next((e for e in (raw or {}).get("events", []) if e.get("id") == event_id), None)
        if not base:
            return None
        ev = copy.deepcopy(base)
    changed, warns = False, []
    if any((not it.get("top_comments")) and (it.get("hn_url") or str(it.get("id", "")).startswith("hn-")) for it in ev.get("items", [])):
        try:
            changed = sources.enrich_event_comments([ev], warns, top_events=1, deadline=dc, max_threads=2) > 0 or changed
        except Exception:
            pass
    missing = [it for it in ev.get("items", []) if not it.get("fulltext")]
    if missing:
        try:
            changed = art.enrich_items(missing, limit=2, deadline=df) > 0 or changed
        except Exception:
            pass
    if changed:
        with st["lock"]:
            raw = st["raw"] or {}
            for i, e in enumerate(raw.get("events", [])):
                if e.get("id") == event_id:
                    raw["events"][i] = ev
                    break
            st["snapshot"] = summarize_brief(raw)
        broadcast_snapshot(v, root)
    return ev


def variant_hint(i, count):
    if count <= 1:
        return ""
    return (f"\n\n【本次为同一热点的第 {i + 1}/{count} 篇】换一个和其他版本不同的标题与开头，切入角度建议："
            f"{ANGLES[i % len(ANGLES)]}；仍然严格遵守以上全部规则，不要提到“第几篇/角度”这些词。")


def next_suffixes(out, date_key, count):
    hhmm = datetime.now().strftime("%H%M")
    base = f"{date_key}-{hhmm}"
    used = [int(p.stem[len(base):].lstrip("-")) for p in (out / "flash").glob(f"{base}*.md")
            if p.stem[len(base):].lstrip("-").isdigit()] if (out / "flash").exists() else []
    n = (max(used) + 1) if used else 1
    return [f"{hhmm}-{n + i}" for i in range(count)]


def start_generation(v, root, event_id, count):
    st = STORE[v]
    count = max(1, min(5, int(count or 1)))
    if st.get("gen") and st["gen"].get("status") == "running":
        return None, "当前方向有文案正在生成，请等它结束"
    if not llm_status(v).get("ready"):
        return None, "未配置大模型 API Key：在 .env 里填 KOUBO_API_KEY 后重启"
    ev = ensure_event(v, root, event_id)
    if not ev:
        return None, "热点不存在或已过期，请刷新后再选"
    try:
        cfg = fetch_feeds.load_config(None, v)
        prof = cfg["profiles"]["flash"]
        template = (HERE / prof["prompt_template"]).read_text(encoding="utf-8")
        now = datetime.now().astimezone()
        brief = {"date": now.strftime("%Y-%m-%d"), "weekday": f"星期{WEEKDAYS[now.weekday()]}", "builders": [],
                 "podcasts": [], "blogs": [], "events": [ev], "extra_signals": [],
                 "vip_signals": (st["raw"] or {}).get("vip_signals", [])[:3],
                 "sourceStatus": (st["raw"] or {}).get("sourceStatus", {})}
        prompt, _ = build_prompt.render_prompt(brief, cfg, template, "flash")
    except Exception as exc:  # noqa: BLE001
        return None, f"提示词构建失败：{type(exc).__name__}: {str(exc)[:100]}"
    out, date_key = out_dir(root, v), now.strftime("%Y-%m-%d")
    job = {"id": time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}", "vertical": v, "eventId": event_id,
           "label": ev.get("label"), "count": count, "status": "running", "started": now_ts(), "ended": None,
           "prompt": prompt, "profile": "flash", "suffixes": next_suffixes(out, date_key, count), "dateKey": date_key,
           "items": [{"i": i + 1, "status": "queued", "text": "", "chars": 0, "reasoning": "", "warnings": [], "file": None,
                      "title": "", "error": None, "started": None, "ended": None, "phase": "排队中"} for i in range(count)]}
    with st["lock"]:
        st["gen"] = job
    broadcast(v, "job", public_job(job))
    threading.Thread(target=_run_gen, args=(v, root, job, cfg), daemon=True).start()
    return job, None


def _run_gen(v, root, job, cfg):
    st, out, sem = STORE[v], out_dir(root, v), threading.Semaphore(2)

    def one(item):
        i = item["i"] - 1
        with sem:
            item.update(status="running", started=now_ts(), phase="模型思考中…", text="")
            broadcast(v, "item", public_job(st["gen"]))
            msgs = [{"role": "user", "content": job["prompt"] + variant_hint(i, job["count"])}]

            def on_reason(piece):
                item["reasoning"] += piece
                if item["phase"] in ("模型思考中…", "排队中"):
                    item["phase"] = "思考中…"
                broadcast(v, "reason", {"job": job["id"], "i": item["i"], "delta": piece})

            def on_delta(piece):
                item["phase"] = "输出中"
                item["text"] += piece
                item["chars"] = len(item["text"])
                broadcast(v, "token", {"job": job["id"], "i": item["i"], "delta": piece, "chars": item["chars"]})

            try:
                text = agent.chat_stream(msgs, cfg, on_delta=on_delta, on_reasoning=on_reason)
                info = save_output.validate(save_output.clean_text(text), cfg, "flash")
                if info["warnings"]:
                    item["phase"] = "校验未过，自动返工中…"
                    broadcast(v, "item", public_job(st["gen"]))
                    fix = ("上面的稿子没有通过自动校验，问题如下：\n- " + "\n- ".join(info["warnings"]) +
                           "\n请只输出修正后的完整稿（保留五个标签与【制作备注】全部保留，不要解释），直接给全文。")
                    text = agent.chat(msgs + [{"role": "assistant", "content": text}, {"role": "user", "content": fix}], cfg)
                    item["text"], item["chars"] = text, len(text)
                    broadcast(v, "replace", {"job": job["id"], "i": item["i"], "text": text})
                meta, day_file = save_output.save(text, str(out), job["dateKey"], cfg, source="ui-stream",
                                                  profile="flash", hhmm=job["suffixes"][i])
                item.update(status="done", phase="完成", title=meta["title"], chars=meta["chars"], warnings=meta["warnings"],
                            ended=now_ts(), file=str(day_file.relative_to(out)).replace("\\", "/"))
            except Exception as exc:  # noqa: BLE001
                item.update(status="error", phase="失败", error=f"{type(exc).__name__}: {str(exc)[:140]}", ended=now_ts())
            broadcast(v, "item", public_job(st["gen"]))
            broadcast_snapshot(v, root)

    ts = [threading.Thread(target=one, args=(it,), daemon=True) for it in job["items"]]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    job["status"] = "done" if all(it["status"] == "done" for it in job["items"]) else "partial"
    job["ended"] = now_ts()
    broadcast(v, "job", public_job(job))
    broadcast_snapshot(v, root)


class Handler(BaseHTTPRequestHandler):
    server_version = "KouboUI/11"
    index_file = HERE / "ui" / "index.html"
    def log_message(self, *a): return
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        body = json.dumps(body, ensure_ascii=False).encode("utf-8") if isinstance(body, (dict, list)) else (body.encode("utf-8") if isinstance(body, str) else body)
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.end_headers()
        try: self.wfile.write(body)
        except Exception: pass
    def _json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads((self.rfile.read(n) if n else b"{}").decode("utf-8") or "{}")
        except Exception: return {}
    @staticmethod
    def _v(src):
        v = str(src.get("vertical") or "ai").lower()
        return v if v in VERTICALS else "ai"
    def do_GET(self):  # noqa: N802
        p = urllib.parse.urlparse(self.path); path = p.path; qs = urllib.parse.parse_qs(p.query)
        if path in ("/", "/index.html"):
            try: return self._send(200, self.index_file.read_bytes(), "text/html; charset=utf-8")
            except Exception: return self._send(500, {"ok": False, "error": "ui/index.html missing"})
        if path == "/api/stream": return self._sse(self._v({"vertical": (qs.get("vertical") or ["ai"])[0]}))
        if path == "/api/state":
            return self._send(200, payload(self._v({"vertical": (qs.get("vertical") or ["ai"])[0]}), HANDLER_ROOT))
        if path == "/api/event":
            ev = ensure_event(self._v({"vertical": (qs.get("vertical") or ["ai"])[0]}), HANDLER_ROOT, (qs.get("id") or [""])[0])
            return self._send(200, {"ok": True, "event": ev}) if ev else self._send(404, {"ok": False, "error": "event not found"})
        if path == "/api/file":
            v = self._v({"vertical": (qs.get("vertical") or ["ai"])[0]})
            out = out_dir(HANDLER_ROOT, v).resolve(); t = (out / (qs.get("path") or [""])[0]).resolve()
            if out not in t.parents or t.suffix not in (".md", ".json", ".txt"): return self._send(400, {"ok": False, "error": "非法路径"})
            if not t.exists(): return self._send(404, {"ok": False, "error": "文件不存在"})
            if t.stat().st_size > 300_000: return self._send(400, {"ok": False, "error": "文件过大"})
            return self._send(200, {"ok": True, "path": str(t.relative_to(out)), "content": t.read_text(encoding="utf-8")})
        return self._send(404, {"ok": False, "error": "not found"})
    def _sse(self, v):
        self.send_response(200)
        for k, val in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-cache"),
                       ("Connection", "keep-alive"), ("X-Accel-Buffering", "no")):
            self.send_header(k, val)
        self.end_headers()
        q = queue.Queue(maxsize=800)
        with STORE[v]["lock"]: STORE[v]["subs"].add(q)
        try:
            self.wfile.write(sse_frame("snapshot", payload(v, HANDLER_ROOT))); self.wfile.flush()
            while True:
                try:
                    self.wfile.write(q.get(timeout=1.0))
                except queue.Empty:
                    self.wfile.write(sse_frame("tick", {"now": now_ts()}))
                self.wfile.flush()
        except Exception: pass
        finally:
            with STORE[v]["lock"]: STORE[v]["subs"].discard(q)
    def do_POST(self):  # noqa: N802
        path, body = urllib.parse.urlparse(self.path).path, self._json()
        if path == "/api/refresh":
            STORE[self._v(body)]["wake"].set(); return self._send(200, {"ok": True})
        if path == "/api/generate":
            v = self._v(body); eid = body.get("event_id") or body.get("eventId")
            if not eid: return self._send(400, {"ok": False, "error": "请先选择一个热点事件"})
            job, err = start_generation(v, HANDLER_ROOT, str(eid), int(body.get("count") or 1))
            return self._send(409, {"ok": False, "error": err}) if err else self._send(200, {"ok": True, "job": public_job(job)})
        if path == "/api/scan":
            STORE[self._v(body)]["wake"].set(); return self._send(200, {"ok": True})
        return self._send(404, {"ok": False, "error": "not found"})


HANDLER_ROOT = DEFAULT_OUTPUT_ROOT


def main(argv=None):
    global HANDLER_ROOT, REFRESH_SECONDS
    ap = argparse.ArgumentParser(description="Live dashboard for koubo agent")
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--output-root", default=DEFAULT_OUTPUT_ROOT); ap.add_argument("--refresh-seconds", type=float, default=30.0)
    ap.add_argument("--no-worker", action="store_true"); ap.add_argument("--open", action="store_true")
    a = ap.parse_args(argv)
    REFRESH_SECONDS = float(a.refresh_seconds)
    agent.load_dotenv()
    HANDLER_ROOT = str(Path(a.output_root).expanduser().resolve())
    Path(HANDLER_ROOT).mkdir(parents=True, exist_ok=True)
    for v in VERTICALS: load_disk(v, HANDLER_ROOT)
    if not a.no_worker:
        for v in VERTICALS: threading.Thread(target=worker, args=(v, HANDLER_ROOT, a.refresh_seconds), daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    url = f"http://{a.host}:{a.port}"
    print(json.dumps({"ok": True, "ui": url, "outputRoot": HANDLER_ROOT, "refreshSeconds": a.refresh_seconds}, ensure_ascii=False))
    if a.open:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try: srv.serve_forever()
    except KeyboardInterrupt: pass
    finally: srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
