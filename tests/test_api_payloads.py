"""Exercise the real SDK serializers with simulated HTTP responses only."""
import json
from urllib.parse import urlparse

import httpx
import requests

from demo.try_r3 import EXAMPLE
from sidekick.ai_agent import AIAgent
from sidekick.github_repo import GitHubRepo
from sidekick.helper import Contract, Review


def test_groq_and_github_payloads(monkeypatch):
    def groq_send(self, request, **kwargs):
        assert request.url.path.endswith("/chat/completions")
        payload = json.loads(request.content)
        schema = payload["response_format"]["json_schema"]
        assert schema["strict"] is True
        fields = schema["schema"]["properties"]["files"]
        assert fields["required"] == list(EXAMPLE) and not fields["additionalProperties"]
        assert payload["model"] == "openai/gpt-oss-20b"
        return httpx.Response(200, request=request, json={
            "id": "example", "object": "chat.completion", "created": 1234, "model": "demo-model",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps({"files": EXAMPLE})}}],
        })

    monkeypatch.setattr(httpx.Client, "send", groq_send)
    contract = Contract("r3-test", "R3", "Borrowing", list(EXAMPLE), [])
    files = AIAgent("demo-key", "openai/gpt-oss-20b").draft(contract, "Borrow books")
    assert files == EXAMPLE

    url = "https://api.github.com/repos/example/library-demo"
    head, base_tree, new_tree, new_commit = [c * 40 for c in "abcd"]
    posts = []

    def github_send(self, request, **kwargs):
        suffix = urlparse(request.url).path.removeprefix("/repos/example/library-demo")
        assert urlparse(request.url).hostname == "api.github.com"
        assert urlparse(request.url).path.startswith("/repos/example/library-demo")
        status = 200
        if request.method == "GET":
            if suffix == "":
                body = {"url": url, "full_name": "example/library-demo"}
            elif suffix == "/branches/main":
                body = {"name": "main", "commit": {"sha": head}}
            elif suffix in ("/branches/sidekick%2Fr3", "/branches/sidekick/r3"):
                body, status = {"message": "Not Found"}, 404
            elif suffix == "/git/commits/" + head:
                body = {"sha": head, "tree": {"sha": base_tree}}
            elif suffix == "/git/trees/" + base_tree:
                body = {"sha": base_tree, "truncated": False,
                        "tree": [{"path": "app/login.py", "type": "blob"}]}
            else:
                raise AssertionError(suffix)
        else:
            assert request.method == "POST"
            data = json.loads(request.body)
            posts.append((suffix, data))
            status = 201
            body = {
                "/git/trees": {"sha": new_tree},
                "/git/commits": {"sha": new_commit},
                "/git/refs": {"ref": "refs/heads/sidekick/r3", "object": {"sha": new_commit}},
            }[suffix]
        response = requests.Response()
        response.status_code = status
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(body).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", github_send)
    repo = GitHubRepo("demo-key", "example/library-demo")
    repo.plan_branch(contract)
    assert repo.publish(Review(contract, 42, head, files)) == new_commit
    assert [p for p, _ in posts] == ["/git/trees", "/git/commits", "/git/refs"]
    assert posts[0][1]["base_tree"] == base_tree
    assert {blob["path"]: blob["content"] for blob in posts[0][1]["tree"]} == EXAMPLE
    assert posts[1][1]["parents"] == [head]
    assert posts[1][1]["tree"] == new_tree
    assert posts[2][1] == {"ref": "refs/heads/sidekick/r3", "sha": new_commit}
