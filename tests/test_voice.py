from sidekick_agents.llm import FakeLLM, LLMError
from sidekick_agents.voice import Voice, check

DRAFT = "Status update: 1 of 3 requirements met.\n- R3 Borrowing [missing] owner Lina: app/borrow.py not found"


def test_good_rewrite_is_used():
    v = Voice(FakeLLM(replies=["Hey, we're at 1 of 3. R3 Borrowing is still missing, app/borrow.py isn't there yet (Lina's)."]))
    assert "Hey" in v.rewrite(DRAFT) and v.used == 1


def test_invented_requirement_falls_back():
    v = Voice(FakeLLM(replies=["1 of 3 done. R3 app/borrow.py missing and R7 is broken too."]))
    assert v.rewrite(DRAFT) == DRAFT and v.fallbacks == 1


def test_invented_file_falls_back():
    v = Voice(FakeLLM(replies=["1 of 3 done. R3 needs app/borrow.py and app/extra.py."]))
    assert v.rewrite(DRAFT) == DRAFT


def test_invented_number_falls_back():
    v = Voice(FakeLLM(replies=["Only 2 of 3 are met. R3 app/borrow.py is missing."]))
    assert v.rewrite(DRAFT) == DRAFT


def test_dropping_a_key_fact_falls_back():
    v = Voice(FakeLLM(replies=["We're at 1 of 3, something is missing."]))   # no R3, no path
    assert v.rewrite(DRAFT) == DRAFT


def test_model_links_are_rejected():
    assert not check("1 of 3. R3 app/borrow.py https://evil.example", DRAFT)


def test_model_error_falls_back():
    v = Voice(FakeLLM())            # no scripted reply -> LLMError
    assert v.rewrite(DRAFT) == DRAFT


def test_footer_is_appended_verbatim_after_the_model_text():
    v = Voice(FakeLLM(replies=["1 of 3 met; R3 app/borrow.py is missing."]))
    out = v.rewrite(DRAFT, footer="Compare: https://github.com/x/y/compare/main...b")
    assert out.endswith("Compare: https://github.com/x/y/compare/main...b")


def test_no_llm_means_plain_template():
    assert Voice(None).rewrite(DRAFT) == DRAFT


def test_classify_is_limited_to_known_actions():
    ok = Voice(FakeLLM(replies=['{"intent": "propose", "req": "R3"}']))
    assert ok.classify("handle R3 for me", {"R3"}, False) == ("propose", "R3")
    bad_req = Voice(FakeLLM(replies=['{"intent": "propose", "req": "R9"}']))
    assert bad_req.classify("handle R9", {"R3"}, False) is None
    bad_intent = Voice(FakeLLM(replies=['{"intent": "delete_repo", "req": ""}']))
    assert bad_intent.classify("nuke it", {"R3"}, False) is None
    no_pending = Voice(FakeLLM(replies=['{"intent": "confirm", "req": ""}']))
    assert no_pending.classify("yes", {"R3"}, False) is None
