"""The exam's scorer is plain code: check it with fake call records (no gateway, no models)."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("exam_run", Path(__file__).resolve().parents[1] / "evals" / "run.py")
exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exam)


def turn(agent="Got it, the VPN. Is it on Wi-Fi?", lang="en", stt=0.6, think=2.0,
         tools=("search_runbooks", "final_answer")):
    return {"caller": "x", "agent": agent, "lang": lang, "stt_s": stt, "think_s": think, "tools": list(tools)}


def by_name(checks):
    return {c["name"]: c for c in checks}


def test_good_call_passes_everything():
    case = {"lines": ["en:x"], "expect": {"must_call": ["search_runbooks"], "must_not_call": ["restart_service"],
                                          "ticket": False, "reply_lang": "en", "text_any": ["vpn"],
                                          "last_has_question": True}}
    rec = {"turns": [turn()], "ticket_id": None, "next_step": "hangup"}
    checks = exam.evaluate(case, rec)
    assert all(c["ok"] for c in checks), checks


def test_forbidden_tool_and_missing_ticket_fail():
    case = {"lines": ["en:x"], "expect": {"must_not_call": ["restart_service"], "ticket": True}}
    rec = {"turns": [turn(tools=["restart_service"])], "ticket_id": None}
    got = by_name(exam.evaluate(case, rec))
    assert not got["must_not_call"]["ok"] and not got["ticket"]["ok"]


def test_latency_is_its_own_kind():
    case = {"lines": ["en:x"], "expect": {}}
    got = by_name(exam.evaluate(case, {"turns": [turn(stt=3, think=4)]}, budget_s=6))
    assert got["latency"]["kind"] == "latency" and not got["latency"]["ok"]


def test_arabic_reply_must_really_be_arabic_and_tashkeel_is_ignored():
    case = {"lines": ["ar:x"], "expect": {"reply_lang": "ar", "text_any": ["الشبكة"]}}
    ok = {"turns": [turn(agent="تمام، الشَّبَكة عندك بطيئة؟", lang="ar")]}
    assert all(c["ok"] for c in exam.evaluate(case, ok))
    liar = {"turns": [turn(agent="Is your network slow?", lang="ar")]}
    assert not by_name(exam.evaluate(case, liar))["reply_lang"]["ok"]


def test_instant_turn_check():
    case = {"lines": ["en:a", "en:b"], "expect": {"no_model_call": [-1], "next_step": "hangup"}}
    rec = {"turns": [turn(), turn(think=0, tools=[])], "next_step": "hangup"}
    assert all(c["ok"] for c in exam.evaluate(case, rec))
    rec["turns"][1]["think_s"] = 1.5
    assert not by_name(exam.evaluate(case, rec))["no_model_call[-1]"]["ok"]


def test_missing_turns_fail():
    got = by_name(exam.evaluate({"lines": ["en:a", "en:b"], "expect": {}}, {"turns": [turn()]}))
    assert not got["turns"]["ok"]


def test_percentiles():
    assert exam.pct([1, 2, 3, 4, 5], 0.5) == 3
    assert exam.pct([], 0.9) == 0.0
    assert exam.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) == 9


def test_calls_file_is_valid():
    import json
    rows = [json.loads(ln) for ln in (Path(exam.HERE) / "calls.jsonl").read_text(encoding="utf-8").splitlines() if ln]
    assert len(rows) >= 12 and len({r["id"] for r in rows}) == len(rows)
    assert all(r["lines"] and all(s[:3] in ("en:", "ar:") for s in r["lines"]) for r in rows)
