import json

import httpx
import pytest
from conftest import URL
from fastapi.testclient import TestClient

from triageai import api, config
from triageai.agent import LLM, Agent


def scripted(*steps):
    """A fake model that makes the given tool calls in order and records what it was sent."""
    queue, sent = list(steps), []

    def handler(request):
        sent.append(json.loads(request.content))
        name, args = queue.pop(0)
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]})

    return LLM("http://model/v1", "fake", transport=httpx.MockTransport(handler)), sent


GOOD = {"files": ["src/parser.py"], "evidence": ["bug:10"], "reply": "Look at the parser."}


def test_search_mode_cites_past_fix(ranker, project):
    result = Agent(ranker).triage("Trailing spaces", "", project.second, 3)
    assert result["files"][0]["path"] == "src/parser.py"
    assert result["files"][0]["past_fixes"] == ["bug:10"]
    assert "#10" in result["reply"]


def test_llm_answer_is_checked(ranker, project):
    llm, sent = scripted(
        ("submit", GOOD),                                              # cites before looking
        ("read_file", {"path": "../../etc/passwd", "start_line": 1}),  # outside the project
        ("similar_bugs", {"query": "trailing spaces"}),
        ("submit", {**GOOD, "files": ["src/invented.py"]}),
        ("submit", GOOD))
    result = Agent(ranker, llm).triage("Trailing spaces", "from me@example.com", project.second, 3)
    assert result["mode"] == "llm" and [f["path"] for f in result["files"]] == ["src/parser.py"]
    errors = [m["content"] for m in sent[-1]["messages"] if m["role"] == "tool" and "error" in m["content"]]
    assert len(errors) == 3
    assert "me@example.com" not in json.dumps(sent)


def test_falls_back_when_model_is_down_or_never_submits(ranker, project):
    down = LLM("http://model/v1", "fake", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    loops, _ = scripted(*[("similar_bugs", {"query": "x"})] * 8)
    for llm in (down, loops):
        result = Agent(ranker, llm).triage("Trailing spaces", "", project.second, 3)
        assert result["mode"] == "search" and result["fallback_reason"]


@pytest.fixture
def client(loaded, monkeypatch):
    conn, _, project = loaded
    conn.commit()
    monkeypatch.setattr(config, "DATABASE_URL", URL)
    monkeypatch.setattr(config, "REPO_SLUG", "acme/app")
    monkeypatch.setattr(config, "REPO_PATH", str(project.path))
    return TestClient(api.app)


def test_person_decides_once(client):
    made = client.post("/triage", json={"title": "Trailing spaces", "body": "me@example.com"})
    assert made.status_code == 201 and made.json()["status"] == "proposed"
    assert made.json()["body"] == "[EMAIL]"
    url = f"/triage/{made.json()['id']}"
    assert client.post(url + "/decision", json={"decision": "approve"}).json()["status"] == "approved"
    assert client.post(url + "/decision", json={"decision": "reject"}).status_code == 409
    assert client.get(url).json()["status"] == "approved"


def test_errors(client, project):
    assert client.get("/triage/999").status_code == 404
    assert client.post("/triage", json={"title": ""}).status_code == 422
    assert client.post("/triage", json={"title": "???"}).status_code == 422
    project.commit("not loaded yet", {"src/new.py": ""})
    assert client.post("/triage", json={"title": "spaces"}).status_code == 503


def test_stats(client):
    body = client.get("/stats").json()
    assert body["queue"] == [{"status": "done", "items": 3}]
    assert {f["path"] for f in body["most_fixed_files"]} == {"src/parser.py", "src/cache.py"}
