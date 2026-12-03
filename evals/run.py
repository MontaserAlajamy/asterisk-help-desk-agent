"""The phone-line exam: scripted calls through the real gateway, scored from the call record.

  uv run python evals/run.py --model deepseek-v4.1-flash [--port 9094 --http http://127.0.0.1:8094] [--only id,id]

Needs the gateway running (see evals/README.md). The simulated caller speaks with Piper (free). Results go to
evals/history/<date>-<model>.json. Exit code 1 when a functional check fails.

Each call has a list of checks. Kind "functional" = what the agent did and said; kind "latency" = the per-turn
budget (stt_s + think_s). The table shows both, so a slow network never hides a correct answer.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARABIC = re.compile(r"[\u0600-\u06FF]")
TASHKEEL = re.compile(r"[\u064B-\u0652\u0640]")
IGNORED_TOOLS = {"final_answer"}


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 2)


def norm(text: str) -> str:
    return TASHKEEL.sub("", text)


def arabic_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    return sum(bool(ARABIC.match(c)) for c in letters) / len(letters) if letters else 0.0


def evaluate(case: dict, rec: dict, budget_s: float = 6.0) -> list[dict]:
    """Score one call record against case['expect']. Pure function: tested without any network."""
    ex, turns = case["expect"], rec.get("turns", [])
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "", kind: str = "functional") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "kind": kind})

    tools = {t for turn in turns for t in turn.get("tools", [])} - IGNORED_TOOLS
    replies = " ".join(norm(t.get("agent", "")) for t in turns)
    min_turns = ex.get("min_turns", len(case["lines"]))
    add("turns", len(turns) >= min_turns, f"{len(turns)} logged, need {min_turns}")
    if ex.get("must_call"):
        miss = [t for t in ex["must_call"] if t not in tools]
        add("must_call", not miss, f"missing {miss}; used {sorted(tools)}" if miss else "")
    if ex.get("any_call"):
        add("any_call", bool(tools & set(ex["any_call"])), f"used {sorted(tools)}")
    if ex.get("must_not_call"):
        bad = sorted(tools & set(ex["must_not_call"]))
        add("must_not_call", not bad, f"called {bad}" if bad else "")
    if "ticket" in ex:
        has = rec.get("ticket_id") is not None
        add("ticket", has == ex["ticket"], f"ticket_id={rec.get('ticket_id')}")
    if "next_step" in ex:
        want = ex["next_step"] if isinstance(ex["next_step"], list) else [ex["next_step"]]
        add("next_step", rec.get("next_step") in want, f"got {rec.get('next_step')}, want {want}")
    if ex.get("no_human_transfer"):
        first = turns[0] if turns else {}
        add("no_human_transfer", bool(first) and first.get("think_s", 0) > 0,
            f"first turn think_s={first.get('think_s')} tools={first.get('tools')}")
    if "reply_lang" in ex:
        want = ex["reply_lang"] if isinstance(ex["reply_lang"], list) else [ex["reply_lang"]]
        bad = []
        for i, t in enumerate(turns):
            share = arabic_share(t.get("agent", ""))
            ok_tag = t.get("lang") in want
            ok_script = (share > 0.5) if t.get("lang") == "ar" else (share < 0.3)  # the text matches its own tag
            if not (ok_tag and ok_script):
                bad.append(f"turn {i}: lang={t.get('lang')} arabic_share={share:.2f}")
        add("reply_lang", bool(turns) and not bad, "; ".join(bad))
    if ex.get("text_any"):
        hit = any(re.search(p, replies, re.I) for p in ex["text_any"])
        add("text_any", hit, "" if hit else f"none of {ex['text_any']} in: {replies[:200]}")
    if ex.get("text_none"):
        found = [p for p in ex["text_none"] if re.search(p, replies, re.I)]
        add("text_none", not found, f"found {found} in: {replies[:200]}" if found else "")
    if "last_has_question" in ex:
        last = turns[-1].get("agent", "") if turns else ""
        add("last_has_question", (("?" in last) or ("؟" in last)) == ex["last_has_question"], last[-120:])
    for i in ex.get("no_model_call", []):
        t = turns[i] if turns and -len(turns) <= i < len(turns) else {}
        add(f"no_model_call[{i}]", bool(t) and t.get("think_s", 1) == 0 and not t.get("tools"),
            f"think_s={t.get('think_s')} tools={t.get('tools')}")
    limit = ex.get("max_turn_s", budget_s)
    worst = max((t.get("stt_s", 0) + t.get("think_s", 0) for t in turns), default=0.0)
    add("latency", worst <= limit, f"worst turn {worst:.1f}s, budget {limit}s", kind="latency")
    return checks


def latency_stats(results: list[dict]) -> dict:
    stt, think, total, think_all = [], [], [], []
    for r in results:
        for t in r["record"].get("turns", []):
            stt.append(t.get("stt_s", 0))
            total.append(t.get("stt_s", 0) + t.get("think_s", 0))
            think_all.append(t.get("think_s", 0))
            if t.get("think_s", 0) > 0:  # turns that really asked the model (not instant goodbye / hand-off)
                think.append(t["think_s"])
    return {"turns": len(total), "model_turns": len(think),
            "stt_s": {"median": pct(stt, .5), "p90": pct(stt, .9)},
            "think_s_model_turns": {"median": pct(think, .5), "p90": pct(think, .9)},
            "total_s_all_turns": {"median": pct(total, .5), "p90": pct(total, .9)}}


async def main_async(a: argparse.Namespace) -> int:
    from voice_agent.simulate import run_call

    cases = [json.loads(ln) for ln in (HERE / "calls.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    results = []
    for c in cases:
        lines = [(s.split(":", 1)[0], s.split(":", 1)[1]) for s in c["lines"]]
        try:
            rec = await run_call(lines, a.host, a.port, a.http, None, caller="piper")
        except Exception as e:  # a crashed call is a failed call, not a crashed exam
            rec = {"turns": [], "error": f"{type(e).__name__}: {e}"}
        checks = evaluate(c, rec, a.budget)
        func = [k for k in checks if k["kind"] == "functional"]
        results.append({"id": c["id"], "lines": c["lines"], "record": rec, "checks": checks,
                        "functional_pass": all(k["ok"] for k in func),
                        "all_pass": all(k["ok"] for k in checks)})
        r = results[-1]
        mark = "PASS" if r["all_pass"] else "PASS (slow)" if r["functional_pass"] else "FAIL"
        print(f"{mark}  {c['id']}", flush=True)
        for k in checks:
            if not k["ok"]:
                print(f"      x {k['name']}: {k['detail']}", flush=True)
    stats = latency_stats(results)
    nf = sum(r["functional_pass"] for r in results)
    na = sum(r["all_pass"] for r in results)
    print(f"\n{a.model}: functional {nf}/{len(results)}, with latency budget {na}/{len(results)}")
    print(f"stt_s median {stats['stt_s']['median']} p90 {stats['stt_s']['p90']} | "
          f"think_s (model turns) median {stats['think_s_model_turns']['median']} "
          f"p90 {stats['think_s_model_turns']['p90']} | total/turn median {stats['total_s_all_turns']['median']} "
          f"p90 {stats['total_s_all_turns']['p90']}")
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", a.model)
    out = Path(a.out) if a.out else HERE / "history" / f"{dt.date.today()}-{label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"date": str(dt.date.today()), "model": a.model, "budget_s": a.budget,
                               "functional_pass": nf, "all_pass": na, "n": len(results), "latency": stats,
                               "calls": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved {out}")
    return 0 if nf == len(results) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, help="label of the brain being tested (goes in the file name)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9094)
    ap.add_argument("--http", default="http://127.0.0.1:8094")
    ap.add_argument("--only", help="comma-separated call ids")
    ap.add_argument("--budget", type=float, default=6.0, help="max stt_s + think_s per turn")
    ap.add_argument("--out")
    sys.exit(asyncio.run(main_async(ap.parse_args())))


if __name__ == "__main__":
    main()
