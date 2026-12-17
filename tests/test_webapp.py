"""The website's backend: projects, per-project memory and database, agent trace."""
import pytest

from sidekick_agents.llm import FakeLLM
from sidekick_agents.repo import FakeRepo
from webapp import db as dbmod, service
from api.index import dispatch

REQS = """
- id: R1
  title: Login
  owner: Lina
  check:
    - file_exists: app/login.py
- id: R2
  title: Returns
  owner: Omar
  check:
    - file_exists: app/returns.py
"""


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "_db", dbmod.SQLiteDB(str(tmp_path)))
    repos = {}

    def make_repo(project):
        return repos.setdefault(project["repo"], FakeRepo({"requirements.yaml": REQS, "app/login.py": "x = 1\n"}))
    monkeypatch.setattr(service, "make_repo", make_repo)
    monkeypatch.setattr(service, "make_llm", lambda p: None)
    monkeypatch.delenv("SIDEKICK_ACCESS_CODE", raising=False)
    return repos, tmp_path


def call(method, path, body=None, query=None, headers=None):
    return dispatch(method, path, query or {}, body or {}, headers or {})


def test_parse_repo_accepts_links():
    assert service.parse_repo("https://github.com/a-b/c.d.git") == "a-b/c.d"
    assert service.parse_repo("owner/name") == "owner/name"
    with pytest.raises(service.UserError):
        service.parse_repo("not a repo")


def test_two_projects_have_their_own_chat_memory_and_database(web):
    repos, folder = web
    s, a = call("POST", "/api/projects", {"repo": "x/one", "name": "One"})
    assert s == 201
    s, b = call("POST", "/api/projects", {"repo": "x/two"})
    a, b = a["project"]["id"], b["project"]["id"]
    assert (folder / f"project_{a}.db").exists() and (folder / f"project_{b}.db").exists()

    s, out = call("POST", f"/api/projects/{a}/run", {"kind": "open", "user_id": 5})
    assert s == 200
    assert "1 of 2" in out["messages"][0]["body"] or "R2" in out["messages"][0]["body"]
    # the workflow: the website ticks the Monitor, which reports to Communication
    assert out["run"]["trace"][:2] == [{"from": "you", "to": "monitor", "type": "Tick"},
                                       {"from": "monitor", "to": "communication", "type": "GapReport"}]
    assert [r["id"] for r in out["status"]["requirements"]] == ["R1", "R2"]

    s, h = call("GET", f"/api/projects/{a}")
    assert len(h["messages"]) == 1 and len(h["runs"]) == 1
    s, h2 = call("GET", f"/api/projects/{b}")
    assert h2["messages"] == [] and h2["status"]["requirements"] == []   # nothing leaked across

    # opening again: memory says nothing changed, so no repeated report
    s, out = call("POST", f"/api/projects/{a}/run", {"kind": "open"})
    assert out["messages"] == []
    # the repo changes: the Monitor notices thanks to the remembered state
    repos["x/one"].files["app/returns.py"] = "y = 2\n"
    s, out = call("POST", f"/api/projects/{a}/run", {"kind": "open"})
    assert len(out["messages"]) == 1 and all(r["status"] == "met" for r in out["status"]["requirements"])


def test_chat_message_is_saved_with_reply(web):
    s, p = call("POST", "/api/projects", {"repo": "x/one"})
    pid = p["project"]["id"]
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "what's missing?",
                                                         "user_id": 7, "name": "Ahmed"})
    assert s == 200
    assert out["messages"][0]["role"] == "user" and out["messages"][0]["author"] == "Ahmed"
    assert any("R2" in m["body"] for m in out["messages"][1:])
    assert out["run"]["trace"][0] == {"from": "you", "to": "communication", "type": "UserText"}


def test_assisted_proposal_survives_between_requests(web, monkeypatch):
    monkeypatch.setattr(service, "make_llm", lambda p: FakeLLM() if p["mode"] == "assisted" else None)
    s, p = call("POST", "/api/projects", {"repo": "x/one", "mode": "assisted"})
    pid = p["project"]["id"]
    call("POST", f"/api/projects/{pid}/run", {"kind": "open", "user_id": 7})
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "/propose R2 handle returns",
                                                         "user_id": 7, "name": "Omar"})
    bot = [m for m in out["messages"] if m["role"] == "bot"]
    assert bot and bot[-1]["buttons"], out
    assert len(out["status"]["pending"]) == 1
    s, h = call("GET", f"/api/projects/{pid}")
    assert len(h["status"]["pending"]) == 1          # remembered in the project's database
    data = bot[-1]["buttons"][1][1]                  # reject
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "decide", "data": data, "user_id": 7})
    assert "rejected" in out["messages"][0]["body"].lower()
    assert out["status"]["pending"] == []


def test_access_code_and_errors(web, monkeypatch):
    monkeypatch.setenv("SIDEKICK_ACCESS_CODE", "s3cret")
    assert call("GET", "/api/projects", query={"ids": [""]})[0] == 401
    assert call("GET", "/api/config")[0] == 200
    ok = call("GET", "/api/projects", query={"ids": [""]}, headers={"x-access-code": "s3cret"})
    assert ok[0] == 200
    monkeypatch.delenv("SIDEKICK_ACCESS_CODE")
    assert call("GET", "/api/projects/../../etc")[0] == 404
    assert call("GET", "/api/projects/zzzzzzzzzz")[0] == 404
    assert call("POST", "/api/projects", {"repo": "nope"})[0] == 400


def test_delete_removes_the_projects_database(web):
    repos, folder = web
    s, p = call("POST", "/api/projects", {"repo": "x/one"})
    pid = p["project"]["id"]
    assert call("DELETE", f"/api/projects/{pid}")[0] == 200
    assert not (folder / f"project_{pid}.db").exists()
    assert call("GET", f"/api/projects/{pid}")[0] == 404
