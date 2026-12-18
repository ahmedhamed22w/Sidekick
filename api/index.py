"""The website's API (one Vercel Python function; also served by serve_web.py locally).

Everything except config, sign-up and log-in needs a signed-in account
(header  Authorization: Bearer <token>). A project is a group chat: only its members
see it; its owner can invite people with a link, rename it, change it or delete it.

GET  /api/config                      what the server has (Groq, GitHub token, storage)
POST /api/auth/signup                 {username, name, password, access_code}
POST /api/auth/login                  {username, password}
POST /api/auth/logout
GET  /api/me
GET  /api/projects                    the group chats I am in
POST /api/projects                    {repo (one or more), name, base, mode, telegram_chat}
POST /api/projects/claim              {ids}: adopt chats made before accounts existed
POST /api/join                        {code}: join a group chat from an invite link
GET  /api/projects/<id>               chat history, workflow runs, status, members
GET  /api/projects/<id>/poll?after=ts new messages from the other members
PATCH /api/projects/<id>              owner: {name, mode, telegram_chat, base, repo}
DELETE /api/projects/<id>             owner: removes the project and its database
POST /api/projects/<id>/invite        owner: a new invite link (the old one stops working)
DELETE /api/projects/<id>/members/<user id>   owner removes someone, or anyone leaves
POST /api/projects/<id>/run           {kind: open|status|say|decide, text, data, tz}
"""
import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from webapp import auth, service  # noqa: E402
from webapp.db import get_db  # noqa: E402

MAX_BODY = 64 * 1024


def dispatch(method, path, query, body, headers):
    """Returns (status, payload). Pure function so it is easy to test."""
    parts = [p for p in path.split("/") if p]
    if parts[:1] != ["api"]:
        return 404, {"error": "not found", "path": path}
    parts = parts[1:]
    try:
        if parts == ["config"] and method == "GET":
            return 200, service.config()
        if parts == ["auth", "signup"] and method == "POST":
            return 201, auth.signup(body.get("username"), body.get("name"), body.get("password"),
                                    body.get("access_code"))
        if parts == ["auth", "login"] and method == "POST":
            return 200, auth.login(body.get("username"), body.get("password"))

        user = auth.current_user(headers)
        if user is None:
            return 401, {"error": "Please log in.", "need_login": True}
        uid = user["id"]
        db = get_db()
        if parts == ["auth", "logout"] and method == "POST":
            auth.logout(headers)
            return 200, {"ok": True}
        if parts == ["me"] and method == "GET":
            return 200, {"user": user}
        if parts == ["projects"] and method == "GET":
            return 200, {"projects": db.user_projects(uid)}
        if parts == ["projects"] and method == "POST":
            p = service.create_project(body.get("repo", ""), body.get("name", ""), body.get("base", ""),
                                       body.get("mode", "warn_only"), body.get("telegram_chat", ""), uid)
            return 201, {"project": p}
        if parts == ["projects", "claim"] and method == "POST":
            return 200, {"claimed": service.claim([str(i) for i in body.get("ids", [])], user)}
        if parts == ["join"] and method == "POST":
            return 200, {"project": service.join(body.get("code", ""), user)}

        if len(parts) >= 2 and parts[0] == "projects":
            pid = parts[1]
            role = db.role(pid, uid)
            if role is None:
                db.get_project(pid)                     # 404 if it does not exist at all
                return 403, {"error": "You are not a member of this chat. Ask its owner for an invite link."}
            owner_only = {"error": "Only the chat's owner can do that."}
            rest = parts[2:]
            if not rest and method == "GET":
                return 200, service.history(pid, user)
            if not rest and method == "PATCH":
                if role != "owner":
                    return 403, owner_only
                fields = {k: body[k] for k in ("name", "mode", "telegram_chat", "base", "repo") if k in body}
                if fields.get("mode") not in (None, "warn_only", "assisted"):
                    return 400, {"error": "mode is warn_only or assisted"}
                return 200, {"project": {**service.update_project(pid, fields), "role": role}}
            if not rest and method == "DELETE":
                if role != "owner":
                    return 403, owner_only
                db.delete_project(pid)
                return 200, {"deleted": pid}
            if rest == ["poll"] and method == "GET":
                return 200, service.poll(pid, float(query.get("after", ["0"])[0] or 0))
            if rest == ["invite"] and method == "POST":
                if role != "owner":
                    return 403, owner_only
                db.set_invite(pid, service.new_invite())
                return 200, {"invite": db.invite(pid)}
            if len(rest) == 2 and rest[0] == "members" and method == "DELETE":
                target = rest[1]
                if target != uid and role != "owner":
                    return 403, owner_only
                if target == uid and role == "owner":
                    return 400, {"error": "The owner cannot leave. Delete the chat instead."}
                db.remove_member(pid, target)
                return 200, {"removed": target}
            if rest == ["run"] and method == "POST":
                # who is speaking comes from the account, never from the request body
                return 200, service.run(pid, body.get("kind", ""), int(uid), user["name"][:40],
                                        body.get("text", ""), str(body.get("data", ""))[:80],
                                        str(body.get("tz", ""))[:60])
    except service.UserError as e:
        return 400, {"error": str(e)}
    except auth.AuthError as e:
        return 401, {"error": str(e)}
    except KeyError:
        return 404, {"error": "That project does not exist (it may have been deleted)."}
    except (TypeError, ValueError) as e:
        return 400, {"error": f"Bad request: {e}"}
    except Exception as e:
        traceback.print_exc()
        return 500, {"error": f"Server error: {type(e).__name__}"}
    return 404, {"error": "not found", "path": path}


class handler(BaseHTTPRequestHandler):
    def _go(self, method):
        url = urlparse(self.path)
        body = {}
        if method in ("POST", "PATCH"):
            n = int(self.headers.get("content-length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, {"error": "body must be a JSON object"})
        headers = {k.lower(): v for k, v in self.headers.items()}
        query = parse_qs(url.query)
        path = url.path
        if path.rstrip("/") == "/api/index" and "__path" in query:   # Vercel rewrite keeps the route here
            path = "/api/" + query.pop("__path")[0]
        status, payload = dispatch(method, path, query, body, headers)
        self._send(status, payload)

    def _send(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")

    def do_PATCH(self):
        self._go("PATCH")

    def do_DELETE(self):
        self._go("DELETE")

    def log_message(self, *args):
        pass
