"""The website's API (one Vercel Python function; also served by serve_web.py locally).

GET  /api/config                      what the server has (Groq, GitHub token, storage)
GET  /api/projects?ids=a,b            the projects this browser knows
POST /api/projects                    {repo (one or more, comma separated), name, base, mode, telegram_chat, user_id}
GET  /api/projects/<id>               chat history, workflow runs, last status
PATCH /api/projects/<id>              {name, mode, telegram_chat, base, repo}
DELETE /api/projects/<id>             removes the project and its database
POST /api/projects/<id>/run           {kind: open|status|say|decide, text, data, user_id, name, tz}
"""
import hmac
import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from webapp import service  # noqa: E402
from webapp.db import get_db  # noqa: E402

MAX_BODY = 64 * 1024


def dispatch(method, path, query, body, headers):
    """Returns (status, payload). Pure function so it is easy to test."""
    parts = [p for p in path.split("/") if p]
    if parts[:1] != ["api"]:
        return 404, {"error": "not found", "path": path}
    parts = parts[1:]
    if parts == ["config"] and method == "GET":
        return 200, service.config()

    code = os.environ.get("SIDEKICK_ACCESS_CODE", "")
    if code and not hmac.compare_digest(headers.get("x-access-code", ""), code):
        return 401, {"error": "This Sidekick needs the access code.", "need_code": True}

    try:
        if parts == ["projects"] and method == "GET":
            ids = [i for i in (query.get("ids", [""])[0]).split(",") if i][:50]
            return 200, {"projects": get_db().projects(ids)}
        if parts == ["projects"] and method == "POST":
            p = service.create_project(body.get("repo", ""), body.get("name", ""), body.get("base", ""),
                                       body.get("mode", "warn_only"), body.get("telegram_chat", ""),
                                       body.get("user_id", ""))
            return 201, {"project": p}
        if len(parts) == 2 and parts[0] == "projects":
            pid = parts[1]
            if method == "GET":
                return 200, service.history(pid)
            if method == "PATCH":
                fields = {k: body[k] for k in ("name", "mode", "telegram_chat", "base", "repo") if k in body}
                if fields.get("mode") not in (None, "warn_only", "assisted"):
                    return 400, {"error": "mode is warn_only or assisted"}
                return 200, {"project": service.update_project(pid, fields)}
            if method == "DELETE":
                get_db().delete_project(pid)
                return 200, {"deleted": pid}
        if len(parts) == 3 and parts[0] == "projects" and parts[2] == "run" and method == "POST":
            return 200, service.run(parts[1], body.get("kind", ""), body.get("user_id", 0),
                                    str(body.get("name", ""))[:40], body.get("text", ""),
                                    str(body.get("data", ""))[:80], str(body.get("tz", ""))[:60])
    except service.UserError as e:
        return 400, {"error": str(e)}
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
