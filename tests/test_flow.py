from conftest import GOOD

BAD = {**GOOD, "app/borrow.py": "from app.nowhere import x\n\ndef borrow(a, b):\n    return x\n"}


def propose(sk, req="R3", user=1):
    sk.tick()
    sk.propose(req, "borrow", user)
    return next(iter(sk.comm.pending), None)


def test_full_flow_publishes_to_new_branch(make, repo):
    sk, note = make([GOOD])
    pid = propose(sk)
    before = dict(repo.files)
    sk.decide(pid, True, 1)
    assert repo.files == before                      # base branch untouched
    assert list(repo.branches) == ["sidekick/r3"]
    assert "Published R3" in note.sent[-1][0]
    assert [t for _, _, t in sk.bus.trace if t in ("ConfirmedContract", "DraftReady", "Verdict", "Published")] == \
        ["ConfirmedContract", "DraftReady", "Verdict", "Published"]

def test_nothing_is_drafted_before_confirmation(make):
    sk, _ = make([GOOD])
    propose(sk)
    assert sk.helper.llm.calls == []

def test_reject_writes_nothing(make, repo):
    sk, note = make([GOOD])
    pid = propose(sk)
    sk.decide(pid, False, 1)
    assert not repo.branches and sk.helper.llm.calls == [] and "rejected" in note.sent[-1][0]

def test_only_requester_can_decide(make, repo):
    sk, note = make([GOOD], approvers=(1, 2))
    pid = propose(sk)
    sk.decide(pid, True, 2)
    assert not repo.branches and "Only the person" in note.sent[-1][0]
    assert pid in sk.comm.pending

def test_unlisted_user_cannot_request(make):
    sk, note = make([GOOD], approvers=(1,))
    sk.tick()
    sk.propose("R3", "x", 99)
    assert not sk.comm.pending and "not on the approver list" in note.sent[-1][0]

def test_hallucinated_draft_is_retried_with_feedback(make, repo):
    sk, _ = make([BAD, GOOD])
    sk.decide(propose(sk), True, 1)
    assert "invented" in sk.helper.llm.calls[1][0] and "sidekick/r3" in repo.branches

def test_three_bad_drafts_publish_nothing(make, repo):
    sk, note = make([BAD, BAD, BAD])
    sk.decide(propose(sk), True, 1)
    assert not repo.branches and "rejected 3 drafts" in note.sent[-1][0]

def test_met_requirement_is_never_touched(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.propose("R1", "improve", 1)
    assert not sk.comm.pending and "already met" in note.sent[-1][0]

def test_existing_file_changed_after_confirm_blocks_publish(make, repo):
    sk, note = make([GOOD])
    pid = propose(sk)
    repo.files["app/borrow.py"] = "# a teammate got there first\n"
    sk.decide(pid, True, 1)
    assert not repo.branches and "already exist" in note.sent[-1][0]

def test_warn_only_mode_has_no_helper_or_verifier(make):
    sk, note = make([GOOD], mode="warn_only")
    assert set(sk.bus.agents) == {"monitor", "communication"}
    sk.tick()
    sk.propose("R3", "x", 1)
    assert not sk.comm.pending and "AI help is off" in note.sent[-1][0]

def test_unknown_requirement(make):
    sk, note = make([GOOD])
    sk.tick()
    sk.propose("R9", "x", 1)
    assert "do not know" in note.sent[-1][0]

def test_pending_survives_restart(make, repo):
    from sidekick_agents import Sidekick
    from sidekick_agents.notifier import ConsoleNotifier
    sk, _ = make([GOOD])
    pid = propose(sk)
    again = Sidekick(repo, ConsoleNotifier(echo=False), None, mode="warn_only", store=sk.store)
    assert pid in again.comm.pending

def test_button_callback(make, repo):
    sk, _ = make([GOOD])
    pid = propose(sk)
    sk.handle_callback(f"confirm:{pid}", 1)
    assert "sidekick/r3" in repo.branches

def test_log_records_each_step(make):
    sk, _ = make([GOOD])
    sk.decide(propose(sk), True, 1)
    events = [e for _, e, _ in sk.store.rows()]
    assert {"gap_report", "proposal", "confirmed", "published"} <= set(events)

def test_threaded_mode(make, repo):
    import time
    sk, _ = make([GOOD])
    sk.start()
    try:
        sk.tick()
        time.sleep(0.5)
        sk.propose("R3", "borrow", 1)
        time.sleep(0.5)
        pid = next(iter(sk.comm.pending))
        sk.decide(pid, True, 1)
        for _ in range(50):
            if repo.branches:
                break
            time.sleep(0.2)
        assert "sidekick/r3" in repo.branches and not sk.bus.errors
    finally:
        sk.stop()
