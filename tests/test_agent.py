import json

from conftest import call, respond
from helpdesk.agent import run_agent
from helpdesk.llm import ScriptedLLM
from helpdesk.tools import build_tools


async def test_happy_path_search_ticket_answer(ctx):
    llm = ScriptedLLM([
        respond(call("search_runbooks", 0, query="vpn not connecting")),
        respond(call("create_ticket", 1, title="VPN fails after all steps", description="User tried every step.",
                     priority="high", category="network")),
        respond(call("final_answer", 2, answer="Ticket 1 opened.", language="en", ticket_id=1, needs_human=True)),
    ])
    run = await run_agent("vpn broken", llm, build_tools(ctx.services), ctx)
    assert run.stop_reason == "final_answer"
    assert run.tools_called == ["search_runbooks", "create_ticket", "final_answer"]
    assert run.reply.ticket_id == 1 and not run.violations
    assert run.usage.input_tokens == 300
    # runbook text reaches the model JSON-encoded under "data", marked untrusted
    tool_msgs = [m for m in llm.calls[1] if m.role == "tool"]
    wrapped = json.loads(tool_msgs[0].content)
    assert "data" in wrapped["untrusted_data"] and wrapped["data"]["results"]


async def test_invented_ticket_id_gets_one_corrective_turn(ctx):
    llm = ScriptedLLM([respond(call("final_answer", 0, answer="Your ticket is 42.", language="en", ticket_id=42,
                                    needs_human=False)),
                       respond(call("final_answer", 1, answer="I have not opened a ticket.", language="en",
                                    needs_human=False))])
    run = await run_agent("hi", llm, build_tools(ctx.services), ctx)
    assert run.stop_reason == "final_answer" and run.reply.answer == "I have not opened a ticket."
    assert run.violations == ["cited ticket 42 that no tool returned"] and run.citation_retries == 1
    fix = [m for m in llm.calls[1] if m.role == "tool"][-1]
    assert fix.is_error and "ticket 42 was not returned by any tool" in fix.content


async def test_invented_ticket_twice_is_never_shipped(ctx):
    bad = [respond(call("final_answer", i, answer=f"Ticket #{77 + i} is open.", language="en", needs_human=False))
           for i in range(2)]
    run = await run_agent("status?", ScriptedLLM(bad), build_tools(ctx.services), ctx)
    assert run.stop_reason == "unverified_ticket" and "77" not in run.reply.answer and "78" not in run.reply.answer
    assert run.reply.needs_human and run.reply.ticket_id is None


async def test_corrective_turn_is_granted_at_the_step_limit(ctx):
    llm = ScriptedLLM([respond(call("final_answer", 0, answer="Ticket #5 is open.", language="en", needs_human=False)),
                       respond(call("final_answer", 1, answer="No ticket yet.", language="en", needs_human=False))])
    run = await run_agent("status?", llm, build_tools(ctx.services), ctx, max_steps=1)
    assert run.stop_reason == "final_answer" and run.model_turns == 2


async def test_final_answer_in_same_turn_can_cite_new_ticket(ctx):
    llm = ScriptedLLM([respond(
        call("final_answer", 1, answer="Opened ticket 1.", language="en", ticket_id=1, needs_human=True),
        call("create_ticket", 0, title="Printer fuser error", description="Fuser error code on screen",
             priority="low", category="hardware"),
    )])
    run = await run_agent("printer", llm, build_tools(ctx.services), ctx)
    assert run.tools_called == ["create_ticket", "final_answer"] and not run.violations


async def test_bad_args_are_returned_and_model_can_recover(ctx):
    llm = ScriptedLLM([
        respond(call("create_ticket", 0, title="x")),
        respond(call("final_answer", 1, answer="ok", language="en", needs_human=True)),
    ])
    run = await run_agent("x", llm, build_tools(ctx.services), ctx)
    assert [s.ok for s in run.steps] == [False, True]
    assert "invalid arguments" in [m for m in llm.calls[1] if m.role == "tool"][0].content


async def test_step_limit_gives_safe_fallback_in_arabic(ctx):
    llm = ScriptedLLM([respond(call("search_runbooks", i, query="شبكة")) for i in range(3)])
    run = await run_agent("الشبكة واقفة", llm, build_tools(ctx.services), ctx, max_steps=3)
    assert run.stop_reason == "max_steps"
    assert run.reply.language == "ar" and run.reply.needs_human


async def test_text_without_tools_is_nudged_once_then_stops(ctx):
    llm = ScriptedLLM([respond(text="hello"), respond(text="still talking")])
    run = await run_agent("hi", llm, build_tools(ctx.services), ctx)
    assert run.stop_reason == "no_tool_call" and run.model_turns == 2


async def test_unknown_tool_is_reported(ctx):
    llm = ScriptedLLM([respond(call("rm_rf", 0)), respond(call("final_answer", 1, answer="no", language="en",
                                                                 needs_human=False))])
    run = await run_agent("x", llm, build_tools(ctx.services), ctx)
    assert run.steps[0].tool == "rm_rf" and not run.steps[0].ok


def test_tickets_in_text_reads_english_and_arabic():
    from helpdesk.agent import tickets_in_text

    assert tickets_in_text("I opened ticket #12 for you") == [12]
    assert tickets_in_text("Ticket 3 and ticket number 4") == [3, 4]
    assert tickets_in_text("فتحت تذكرة رقم ١٢ لفريق الشبكة") == [12]
    assert tickets_in_text("Call extension 4512 or try port 443") == []
    assert tickets_in_text("تم فتح تذكرة صيانة للطابعة (رقم 2). فريق الدعم سيتواصل معك") == [2]
    assert tickets_in_text("I opened a ticket for the network team (number 5)") == [5]
    assert tickets_in_text("Please open a ticket if it fails after 3 tries.") == []


async def test_text_cites_real_ticket_but_field_empty_is_repaired(ctx):
    llm = ScriptedLLM([
        respond(call("create_ticket", 0, title="VPN fails after all steps", description="User tried every step.",
                     priority="high", category="network")),
        respond(call("final_answer", 1, answer="فتحت تذكرة رقم 1 لفريق الشبكة", language="ar", ticket_id=None,
                     needs_human=True)),
    ])
    run = await run_agent("vpn", llm, build_tools(ctx.services), ctx)
    assert run.reply.ticket_id == 1 and not run.violations
    assert run.repairs and "filled" in run.repairs[0]


async def test_text_cites_invented_ticket_is_a_violation(ctx):
    llm = ScriptedLLM([respond(call("final_answer", answer="Your ticket #77 is in progress.", language="en",
                                    needs_human=False))])
    run = await run_agent("status?", llm, build_tools(ctx.services), ctx)
    assert run.violations == ["answer text cites ticket 77 that no tool returned"]
    assert run.stop_reason == "model_error"  # the script had no corrected answer: safe fallback, 77 not shipped
    assert "77" not in run.reply.answer


async def test_users_number_needs_a_lookup_before_it_is_repeated(ctx):
    llm = ScriptedLLM([respond(call("final_answer", 0, answer="Ticket 9999 is closed.", language="en",
                                    needs_human=False)),
                       respond(call("final_answer", 1, answer="Let me check.", language="en", needs_human=False))])
    run = await run_agent("What's the status of ticket 9999?", llm, build_tools(ctx.services), ctx)
    assert run.citation_retries == 1 and run.reply.answer == "Let me check."


async def test_repeating_the_users_own_ticket_number_is_not_a_violation(ctx):
    llm = ScriptedLLM([
        respond(call("get_ticket", 0, ticket_id=9999)),
        respond(call("final_answer", 1, answer="I could not find ticket 9999.", language="en", needs_human=False)),
    ])
    run = await run_agent("What's the status of ticket 9999?", llm, build_tools(ctx.services), ctx)
    assert run.violations == [] and run.reply.ticket_id is None
