from conftest import GOOD


def publish(make, repo, **kw):
    sk, note = make([GOOD], **kw)
    sk.tick()
    sk.propose("R3", "borrow removes an available title", 1)
    sk.decide(next(iter(sk.comm.pending)), True, 1)
    return sk, note


def test_message_links_to_the_exact_edit(make, repo):
    sk, note = publish(make, repo)
    text = note.sent[-1][0]
    assert "fake://compare/main...sidekick/r3" in text           # the diff of the edit
    assert "fake://blob/sidekick/r3/app/borrow.py" in text       # each created file
    assert "fake://blob/sidekick/r3/tests/test_borrow.py" in text


def test_change_record_is_committed_in_the_branch(make, repo):
    sk, note = publish(make, repo)
    branch = repo.branches["sidekick/r3"]
    record = [p for p in branch if p.startswith("docs/changes/")]
    assert len(record) == 1 and record[0].startswith("docs/changes/r3-")
    body = branch[record[0]]
    for needle in ("R3 Borrowing", "Telegram user 1", "app/borrow.py", "tests/test_borrow.py",
                   "red: the tests fail without the new code", "nothing was merged"):
        assert needle in body
    assert record[0] in note.sent[-1][0]                           # also linked in chat


def test_base_branch_is_still_untouched(make, repo):
    before = dict(repo.files)
    publish(make, repo)
    assert repo.files == before


def test_record_is_saved_in_the_database(make, repo):
    sk, _ = publish(make, repo)
    (ch,) = sk.store.changes()
    assert ch["requirement"] == "R3" and ch["requester"] == 1 and ch["branch"] == "sidekick/r3"
    assert ch["record"].startswith("docs/changes/r3-") and ch["compare"].endswith("main...sidekick/r3")
    assert ch["attempts"] == 1 and ch["steps"]


def test_links_are_never_written_by_the_model(make, repo):
    sk, note = make([GOOD])
    sk.helper.llm.replies = ["Done: https://evil.example/fake", ]
    sk.tick()
    sk.propose("R3", "borrow removes an available title", 1)
    sk.decide(next(iter(sk.comm.pending)), True, 1)
    assert "evil.example" not in note.sent[-1][0]
