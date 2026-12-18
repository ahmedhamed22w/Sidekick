from conftest import GOOD
from sidekick_agents.intent import route

KNOWN = {"R1", "R3"}


def r(text, pending=False):
    return route(text, KNOWN, pending)


def test_rules_understand_plain_sentences():
    assert r("what's missing?").name == "gaps"
    assert r("where are we on the project").name == "status"
    i = r("can you write R3 so borrow removes the book?")
    assert (i.name, i.req) == ("propose", "R3")
    assert r("is R3 done?").name == "status"
    assert r("hello, thanks!").name == "chat"


def test_unknown_requirement_is_never_proposed():
    assert r("build R9 please").name == "chat"


def test_yes_and_no_only_count_with_one_pending_proposal():
    assert r("yes").name == "chat"
    assert r("yes", True).name == "confirm"
    assert r("cancel", True).name == "reject"


def test_plain_status_question_gets_a_report(make):
    sk, note = make([GOOD], mode="warn_only")
    sk.tick()
    n = len(note.sent)
    sk.handle_text("hey, what's missing?", 1)
    assert len(note.sent) == n + 1 and "R3" in note.sent[-1][0]


def test_asking_twice_answers_twice(make):
    sk, note = make([GOOD], mode="warn_only")
    sk.tick()
    sk.handle_text("status?", 1)
    sk.handle_text("status?", 1)
    assert sum("Status update" in t for t, _ in note.sent) == 3


def test_plain_request_makes_a_contract_and_plain_yes_confirms(make, repo):
    sk, note = make([GOOD])
    sk.tick()
    sk.handle_text("can you write R3? borrow removes an available title and returns True, else False", 1)
    assert len(sk.comm.pending) == 1 and note.sent[-1][1]          # buttons shown
    assert not repo.branches                                       # a sentence never writes
    sk.handle_text("confirm", 1)
    assert "sidekick/r3" in repo.branches


def test_someone_elses_yes_does_not_confirm(make, repo):
    sk, note = make([GOOD], approvers=(1, 2))
    sk.tick()
    sk.handle_text("please create R3, borrow returns True when it removes a title", 1)
    sk.handle_text("yes", 2)                                       # user 2 has no pending proposal
    assert not repo.branches and len(sk.comm.pending) == 1


def test_warn_only_never_calls_the_model(make):
    sk, note = make([GOOD], mode="warn_only")
    sk.tick()
    sk.handle_text("what's missing?", 1)
    sk.handle_text("how are you doing?", 1)
    assert sk.helper is None and sk.voice.llm is None and "AI help is off" in note.sent[-1][0]


def test_teammate_voice_in_assisted_mode(make):
    sk, note = make([GOOD])
    sk.helper.llm.replies = [
        "We're at 1 of 2 right now. R1 is done, but R3 Borrowing is the gap: app/borrow.py and tests/test_borrow.py aren't there yet."]
    sk.tick()
    assert note.sent[-1][0].startswith("We're at 1 of 2")


def test_small_talk_is_answered_from_facts_only(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.helper.llm.replies = ["Doing fine! R3 is the only thing left to do."]
    sk.handle_text("how's it going?", 1)
    assert note.sent[-1][0] == "Doing fine! R3 is the only thing left to do."
    sk.helper.llm.replies = ["Great, and by the way R8 is done and I merged it."]   # invented facts
    sk.handle_text("how's it going?", 1)
    assert "merged it" not in note.sent[-1][0] and "confirm" in note.sent[-1][0]


def test_model_classifier_handles_odd_phrasing(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.helper.llm.replies = ['{"intent": "propose", "req": "R3"}']
    sk.handle_text("R3 needs doing, it should borrow a title from the list", 1)
    assert len(sk.comm.pending) == 1


def test_plain_language_request_selects_requirement_by_title(make, repo):
    sk, note = make([GOOD])
    sk.tick()
    sk.handle_text("The borrowing workflow is missing. Please implement it.", 1)
    assert len(sk.comm.pending) == 1 and note.sent[-1][1]
    assert "R3" in note.sent[-1][0]
    assert not repo.branches
    sk.handle_text("confirm", 1)
    assert "sidekick/r3" in repo.branches




def test_generic_request_asks_when_multiple_requirements_are_incomplete():
    from sidekick_agents.intent import route
    from sidekick_agents.messages import ReqState
    states = {
        "R3": ReqState("R3", "Borrowing workflow", "app", "missing", [], ["app/borrow.py"]),
        "R4": ReqState("R4", "Return workflow", "app", "missing", [], ["app/returns.py"]),
    }
    intent = route("Please implement the missing feature", states, requirements=states)
    assert intent.name == "clarify" and "R3" in intent.text and "R4" in intent.text


def test_priority_request_selects_highest_priority_incomplete_requirement():
    from sidekick_agents.intent import route
    from sidekick_agents.messages import ReqState
    states = {
        "R3": ReqState("R3", "Borrowing workflow", "app", "missing", [], ["app/borrow.py"]),
        "R4": ReqState("R4", "Return workflow", "app", "failing", [], ["app/returns.py"]),
    }
    intent = route("Please implement the highest priority incomplete requirement", states,
                   requirements=states)
    assert (intent.name, intent.req) == ("propose", "R4")


def test_guardrail_declines_questions_outside_the_project(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.comm.scope = "the project Library (repository a/library)"
    sk.helper.llm.replies = ["OFF_TOPIC"]
    sk.handle_text("what's the capital of France?", 1)
    assert note.sent[-1][0].startswith("I can only help with the project Library (repository a/library)")
    assert "GUARDRAIL" in sk.helper.llm.chat_calls[-1][0]
    assert sk.store.rows()[-2][1] == "off_topic"
    sk.helper.llm.replies = ["Hey! R3 is the one still open."]          # on-topic still answered
    sk.handle_text("hey, anything left for me?", 1)
    assert note.sent[-1][0] == "Hey! R3 is the one still open."


def test_guardrail_also_covers_requests_that_look_like_work(make, repo):
    from conftest import GOOD as G
    sk, note = make([G])
    sk.tick()
    sk.comm.states["R1"].status = "missing"          # two open requirements -> a generic ask is unclear
    sk.helper.llm.replies = ['{"on_topic": false}']
    sk.handle_text("please write me a poem about cats", 1)
    assert note.sent[-1][0].startswith("I can only help with") and not sk.comm.pending and not repo.branches
    sk.helper.llm.replies = ['{"on_topic": true}']
    sk.handle_text("please implement the missing feature", 1)
    assert note.sent[-1][0].startswith("Sure")


def test_greetings_are_never_blocked(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.helper.llm.replies = ["OFF_TOPIC", "Hey! Good to see you."]
    sk.handle_text("hi!", 1)
    assert note.sent[-1][0] == "Hey! Good to see you."
