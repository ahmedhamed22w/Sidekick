"""Run the Sidekick website locally:  python serve_web.py   then open http://localhost:8000

Same code Vercel runs: public/ for the page, api/index.py for the API.
Reads GROQ_API_KEY, GITHUB_TOKEN, TELEGRAM_TOKEN... from .env if present.
"""
import mimetypes
import os
import sys
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(ROOT, "public")


def load_env(path=os.path.join(ROOT, ".env")):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip('"').strip("'")


load_env()
sys.path.insert(0, ROOT)
from api.index import handler as ApiHandler  # noqa: E402


class Handler(ApiHandler):
    def do_GET(self):
        if self.path.startswith("/api/"):
            return super().do_GET()
        rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        full = os.path.realpath(os.path.join(PUBLIC, rel))
        if not full.startswith(os.path.realpath(PUBLIC)) or not os.path.isfile(full):
            full = os.path.join(PUBLIC, "index.html")
        data = open(full, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(full)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Sidekick website on http://localhost:{port}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
