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

    def make_repo(project, full):
        return repos.setdefault(full, FakeRepo({"requirements.yaml": REQS, "app/login.py": "x = 1\n"}))
    monkeypatch.setattr(service, "make_repo", make_repo)
    monkeypatch.setattr(service, "make_llm", lambda p: None)
    monkeypatch.delenv("SIDEKICK_ACCESS_CODE", raising=False)
    AS.clear()
    AS.update(signup("ahmed", "Ahmed"))           # every call below is made by this account
    return repos, tmp_path


AS = {}


def signup(username, name, password="test-password-1", code=None):
    body = {"username": username, "name": name, "password": password}
    if code is not None:
        body["access_code"] = code
    s, out = dispatch("POST", "/api/auth/signup", {}, body, {})
    assert s == 201, out
    return {"authorization": "Bearer " + out["token"]}


def call(method, path, body=None, query=None, headers=None):
    return dispatch(method, path, query or {}, body or {}, AS if headers is None else headers)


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

    s, out = call("POST", f"/api/projects/{a}/run", {"kind": "open"})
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
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "what's missing?"})
    assert s == 200
    assert out["messages"][0]["role"].startswith("user:") and out["messages"][0]["author"] == "Ahmed"
    assert any("R2" in m["body"] for m in out["messages"][1:])
    assert out["run"]["trace"][0] == {"from": "you", "to": "communication", "type": "UserText"}


def test_assisted_proposal_survives_between_requests(web, monkeypatch):
    monkeypatch.setattr(service, "make_llm", lambda p: FakeLLM() if p["mode"] == "assisted" else None)
    s, p = call("POST", "/api/projects", {"repo": "x/one", "mode": "assisted"})
    pid = p["project"]["id"]
    call("POST", f"/api/projects/{pid}/run", {"kind": "open"})
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "/propose R2 handle returns",
                                                         "user_id": 7, "name": "Omar"})
    bot = [m for m in out["messages"] if m["role"] == "bot"]
    assert bot and bot[-1]["buttons"], out
    assert len(out["status"]["pending"]) == 1
    s, h = call("GET", f"/api/projects/{pid}")
    assert len(h["status"]["pending"]) == 1          # remembered in the project's database
    data = bot[-1]["buttons"][1][1]                  # reject
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "decide", "data": data})
    assert "rejected" in out["messages"][0]["body"].lower()
    assert out["status"]["pending"] == []


def test_errors(web):
    assert call("GET", "/api/projects/../../etc")[0] == 404
    assert call("GET", "/api/projects/zzzzzzzzzz")[0] == 404
    assert call("POST", "/api/projects", {"repo": "nope"})[0] == 400


def test_accounts_sign_up_log_in_and_log_out(web, monkeypatch):
    assert call("GET", "/api/config", headers={})[0] == 200          # public
    assert call("GET", "/api/projects", headers={})[0] == 401        # everything else needs a log-in
    assert call("GET", "/api/me", headers={"authorization": "Bearer nonsense"})[0] == 401
    # sign-up checks
    bad = lambda body: dispatch("POST", "/api/auth/signup", {}, body, {})[0]
    assert bad({"username": "ahmed", "password": "test-password-1"}) == 400      # taken
    assert bad({"username": "x", "password": "test-password-1"}) == 400          # too short
    assert bad({"username": "lina", "password": "short"}) == 400                  # weak password
    # the team access code gates sign-up only
    monkeypatch.setenv("SIDEKICK_ACCESS_CODE", "team-code")
    assert bad({"username": "lina", "password": "test-password-1", "access_code": "wrong"}) == 400
    lina = signup("lina", "Lina", code="team-code")
    assert call("GET", "/api/me", headers=lina)[1]["user"]["name"] == "Lina"
    # log in / log out
    s, out = dispatch("POST", "/api/auth/login", {}, {"username": "LINA", "password": "test-password-1"}, {})
    assert s == 200 and out["user"]["username"] == "lina" and "pw" not in out["user"]
    assert dispatch("POST", "/api/auth/login", {}, {"username": "lina", "password": "nope-nope"}, {})[0] == 401
    assert dispatch("POST", "/api/auth/login", {}, {"username": "ghost", "password": "nope-nope"}, {})[0] == 401
    h = {"authorization": "Bearer " + out["token"]}
    assert call("POST", "/api/auth/logout", headers=h)[0] == 200
    assert call("GET", "/api/me", headers=h)[0] == 401                   # that session is gone
    assert call("GET", "/api/me", headers=lina)[0] == 200                # the other one is not
    # passwords are stored hashed
    assert dbmod.get_db().user_by_name("lina")["pw"].startswith("pbkdf2$")


def test_group_chat_with_several_members(web):
    s, p = call("POST", "/api/projects", {"repo": "x/one", "name": "Team"})
    pid = p["project"]["id"]
    lina = signup("lina", "Lina")
    omar = signup("omar", "Omar")
    # not a member yet: cannot see or use the chat, and it is not in her list
    assert call("GET", f"/api/projects/{pid}", headers=lina)[0] == 403
    assert call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "hi"}, headers=lina)[0] == 403
    assert call("GET", "/api/projects", headers=lina)[1]["projects"] == []
    # the owner shares the invite link; members cannot see it
    s, h = call("GET", f"/api/projects/{pid}")
    code = h["invite"]
    assert code and h["project"]["role"] == "owner"
    assert call("POST", "/api/join", {"code": "bogus"}, headers=lina)[0] == 400
    s, j = call("POST", "/api/join", {"code": code}, headers=lina)
    assert s == 200 and j["project"]["role"] == "member" and j["project"]["members"] == 2
    call("POST", "/api/join", {"code": code}, headers=omar)
    s, h = call("GET", f"/api/projects/{pid}", headers=lina)
    assert h["invite"] is None and [m["name"] for m in h["members"]] == ["Ahmed", "Lina", "Omar"]

    # everyone talks in the same chat, under their own name; the others see it by polling
    call("POST", f"/api/projects/{pid}/run", {"kind": "open"})
    since = h["messages"][-1]["ts"] if h["messages"] else 0
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "what's missing?",
                                                         "name": "Spoofed", "user_id": 1}, headers=lina)
    assert out["messages"][0]["author"] == "Lina"                     # name and id come from the account
    s, seen = call("GET", f"/api/projects/{pid}/poll", query={"after": [str(since)]}, headers=omar)
    authors = [m["author"] for m in seen["messages"]]
    assert "Lina" in authors and "Sidekick" in authors and seen["status"]["requirements"]

    # only the owner changes or deletes the chat; a member can leave
    assert call("PATCH", f"/api/projects/{pid}", {"name": "Mine now"}, headers=lina)[0] == 403
    assert call("DELETE", f"/api/projects/{pid}", headers=lina)[0] == 403
    assert call("POST", f"/api/projects/{pid}/invite", headers=lina)[0] == 403
    lina_id = call("GET", "/api/me", headers=lina)[1]["user"]["id"]
    assert call("DELETE", f"/api/projects/{pid}/members/{lina_id}", headers=lina)[0] == 200
    assert call("GET", f"/api/projects/{pid}", headers=lina)[0] == 403
    # a new invite link stops the old one
    s, new = call("POST", f"/api/projects/{pid}/invite")
    assert new["invite"] != code and call("POST", "/api/join", {"code": code}, headers=lina)[0] == 400


def test_only_the_requester_can_confirm_in_a_group(web, monkeypatch):
    monkeypatch.setattr(service, "make_llm", lambda p: FakeLLM())
    s, p = call("POST", "/api/projects", {"repo": "x/one", "mode": "assisted"})
    pid = p["project"]["id"]
    lina = signup("lina", "Lina")
    call("POST", "/api/join", {"code": call("GET", f"/api/projects/{pid}")[1]["invite"]}, headers=lina)
    call("POST", f"/api/projects/{pid}/run", {"kind": "open"})
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "please write R2 for returns"})
    pending = out["status"]["pending"][0]["id"]
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "decide", "data": f"confirm:{pending}"},
                  headers=lina)
    assert out["messages"][-1]["body"].startswith(f"Only the person who requested proposal {pending}")
    assert call("GET", f"/api/projects/{pid}")[1]["status"]["pending"]          # still open


def test_chats_from_before_accounts_can_be_claimed(web):
    old = service.create_project("x/one", "Old chat")                 # made with no owner
    s, out = call("POST", "/api/projects/claim", {"ids": [old["id"], "zzzzzzzzzz"]})
    assert out["claimed"] == [old["id"]]
    lina = signup("lina", "Lina")
    assert call("POST", "/api/projects/claim", {"ids": [old["id"]]}, headers=lina)[1]["claimed"] == []


def test_delete_removes_the_projects_database(web):
    repos, folder = web
    s, p = call("POST", "/api/projects", {"repo": "x/one"})
    pid = p["project"]["id"]
    assert call("DELETE", f"/api/projects/{pid}")[0] == 200
    assert not (folder / f"project_{pid}.db").exists()
    assert call("GET", f"/api/projects/{pid}")[0] == 404


def test_one_chat_can_watch_several_repositories(web):
    repos, folder = web
    s, p = call("POST", "/api/projects", {"repo": "x/one, https://github.com/x/two x/one", "name": "Both"})
    assert s == 201 and p["project"]["repo"] == "x/one,x/two"          # duplicates dropped
    pid = p["project"]["id"]
    repos.setdefault("x/two", FakeRepo({"requirements.yaml": REQS, "app/returns.py": "y = 1\n"}))

    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "open"})
    authors = [m["author"] for m in out["messages"]]
    assert authors == ["Sidekick · one", "Sidekick · two"]              # one report per repo, tagged
    reqs = {(r["repo"], r["id"]): r["status"] for r in out["status"]["requirements"]}
    assert reqs[("x/one", "R2")] == "missing" and reqs[("x/two", "R1")] == "missing"
    assert {t["repo"] for t in out["run"]["trace"]} == {"x/one", "x/two"}

    # naming a repo sends the question only to that repo's agents
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "what's missing in two?"})
    bots = [m for m in out["messages"] if m["role"] == "bot"]
    assert len(bots) == 1 and bots[0]["author"] == "Sidekick · two" and "R1" in bots[0]["body"]
    # a progress question without a name: every repo answers
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say", "text": "what's missing?"})
    assert [m["author"] for m in out["messages"] if m["role"] == "bot"] == ["Sidekick · one", "Sidekick · two"]

    # memory is kept per repo, and survives a reload
    s, h = call("GET", f"/api/projects/{pid}")
    assert h["status"]["repos"] == ["x/one", "x/two"] and len(h["status"]["requirements"]) == 4

    # remove a repo, add another
    s, upd = call("PATCH", f"/api/projects/{pid}", {"repo": "x/two x/three"})
    assert s == 200 and upd["project"]["repo"] == "x/two,x/three"
    s, h = call("GET", f"/api/projects/{pid}")
    assert {r["repo"] for r in h["status"]["requirements"]} == {"x/two"}   # x/one's memory dropped
    s, err = call("PATCH", f"/api/projects/{pid}", {"repo": "a/1 a/2 a/3 a/4 a/5 a/6"})
    assert s == 400


def test_multi_repo_proposal_asks_which_repo_and_decides_in_the_right_one(web, monkeypatch):
    repos, folder = web
    monkeypatch.setattr(service, "make_llm", lambda p: FakeLLM())
    s, p = call("POST", "/api/projects", {"repo": "x/one x/two", "mode": "assisted"})
    pid = p["project"]["id"]
    call("POST", f"/api/projects/{pid}/run", {"kind": "open"})
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say",
                                                         "text": "please write R2 so returns work"})
    assert "Which repository" in out["messages"][-1]["body"] and not out["status"]["pending"]
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "say",
                                                         "text": "please write R2 in two so returns work"})
    pend = out["status"]["pending"]
    assert len(pend) == 1 and pend[0]["repo"] == "x/two"
    s, out = call("POST", f"/api/projects/{pid}/run", {"kind": "decide",
                                                         "data": f"reject:{pend[0]['id']}"})
    assert "rejected" in out["messages"][-1]["body"] and out["messages"][-1]["author"] == "Sidekick · two"
