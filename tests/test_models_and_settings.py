"""Model settings, the local-only guard, and the Claude provider's request shape (against a fake API server)."""
import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def env(tmp_path, monkeypatch):
    from repo_atlas import config, llm, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    store.init()
    from repo_atlas.api import app
    return TestClient(app, base_url="http://127.0.0.1:47821"), llm, tmp_path


def test_other_sites_and_rebinding_hosts_are_refused(env):
    c, _, _ = env
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/health", headers={"origin": "http://127.0.0.1:47821"}).status_code == 200
    assert c.post("/api/repos", json={"url": "a/b"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert c.put("/api/settings", json={"provider": "none"}, headers={"origin": "http://localhost.evil.example"}).status_code == 403
    assert c.get("/api/health", headers={"host": "attacker.example:47821"}).status_code == 403
    # the test client's default host name goes through DNS like any other, so a rebinding page can be served under it
    assert c.get("/api/health", headers={"host": "testserver"}).status_code == 403


def test_opaque_origin_pages_are_refused(env, monkeypatch):
    """Any website can send `Origin: null` (from a sandboxed iframe), and a POST with no body needs no preflight, so
    without this check another site could make the server call the model with the saved key, node after node."""
    c, _, _ = env
    from repo_atlas import ingest
    started = []
    monkeypatch.setattr(ingest, "start", lambda url, **kw: started.append(url) or "a__b")
    assert c.post("/api/repos/a__b/explain", params={"node": "n"}, headers={"origin": "null"}).status_code == 403
    assert c.post("/api/settings/check", headers={"origin": "null"}).status_code == 403
    assert c.post("/api/repos", json={"url": "a/b"}, headers={"origin": "null"}).status_code == 403
    assert started == []
    assert c.post("/api/repos", json={"url": "a/b"}, headers={"origin": "http://127.0.0.1:47821"}).status_code == 202
    assert started == ["a/b"]


def test_settings_never_return_the_key_and_file_is_private(env):
    c, llm, tmp = env
    st = c.get("/api/settings").json()
    assert st["provider"] == "none" and st["chat_model"] is None and st["anthropic"]["key"] is False
    r = c.put("/api/settings", json={"provider": "anthropic", "anthropic_api_key": "sk-ant-test-123456789abcd"})
    body = r.json()
    assert r.status_code == 200 and "sk-ant-test" not in json.dumps(body)
    assert body["anthropic"] == {"key": True, "key_source": "saved", "key_hint": "…abcd", "model": "claude-opus-5-5",
                                 "models": llm.CLAUDE_MODELS}
    assert body["provider"] == "anthropic" and body["chat_model"] == "claude-opus-5-5"
    assert stat.S_IMODE(os.stat(tmp / "config.json").st_mode) == 0o600
    assert c.put("/api/settings", json={"anthropic_model": "gpt-4"}).status_code == 422
    assert c.put("/api/settings", json={"ollama_url": "file:///etc"}).status_code == 422
    assert c.put("/api/settings", json={"provider": "magic"}).status_code == 422


def test_environment_key_wins_and_is_not_saved(env, monkeypatch):
    c, llm, tmp = env
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-env-wxyz")
    st = c.get("/api/settings").json()
    assert st["provider"] == "anthropic" and st["anthropic"]["key_source"] == "env" and st["anthropic"]["key_hint"] == "…wxyz"
    assert not (tmp / "config.json").exists()


@pytest.mark.parametrize("text", ["null", "[]", '"auto"', '{"ollama_model": 7, "ollama_url": ["x"], "anthropic_api_key": 1, '
                                  '"anthropic_model": {}, "provider": 3}'])
def test_a_settings_file_edited_into_the_wrong_shape_does_not_stop_the_app(env, monkeypatch, text):
    """config.json may be edited by hand. Valid JSON that is not an object of strings (an emptied file saved as
    null, a number where a model name goes) used to raise on every request, the home screen's health check included."""
    c, llm, tmp = env
    (tmp / "config.json").write_text(text)
    assert llm.settings() == llm.DEFAULTS
    monkeypatch.setattr(llm, "models", lambda refresh=False: ["qwen2.5-coder:7b"])
    assert llm.pick_chat_model() == "qwen2.5-coder:7b"
    st = c.get("/api/health")
    assert st.status_code == 200 and st.json()["model"]["anthropic"]["key"] is False
    # what is written correctly in the same file is still used, and saving from the Settings screen repairs the rest
    (tmp / "config.json").write_text('{"provider": "none", "ollama_model": 7}')
    assert llm.settings()["provider"] == "none" and llm.settings()["ollama_model"] == ""
    assert c.put("/api/settings", json={"provider": "ollama"}).status_code == 200
    assert json.loads((tmp / "config.json").read_text()) == {**llm.DEFAULTS, "provider": "ollama"}


class FakeClaude(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        # current SDKs send the key as a bearer token; older ones as x-api-key
        key = self.headers.get("x-api-key") or (self.headers.get("authorization") or "").removeprefix("Bearer ")
        FakeClaude.seen.append({"path": self.path, "key": key})
        if key != "sk-good":
            return self._send(401, json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}))
        self._send(200, json.dumps({"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5",
                                    "created_at": "2026-01-01T00:00:00Z"}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FakeClaude.seen.append({"path": self.path, "beta": self.headers.get("anthropic-beta"), "body": body})
        msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": None,
               "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 1}}
        if body.get("stream"):
            events = [("message_start", {"type": "message_start", "message": {**msg, "content": []}}),
                      ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
                      ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Login is "}}),
                      ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "handled in auth.py [1]."}}),
                      ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                      ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}}),
                      ("message_stop", {"type": "message_stop"})]
            return self._send(200, "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events), "text/event-stream")
        text = 'Here you go:\n{"p1": {"title": "Auth", "summary": "Signs people in."}}'
        self._send(200, json.dumps({**msg, "content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}))


@pytest.fixture
def fake_claude(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeClaude)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    FakeClaude.seen = []
    yield FakeClaude.seen
    server.shutdown()


def test_claude_requests_have_the_right_shape(env, fake_claude, monkeypatch):
    c, llm, _ = env
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-good")
    msgs = [{"role": "system", "content": "You describe code."}, {"role": "user", "content": "Name p1."}]

    out = llm.chat(msgs, json_mode=True, temperature=0.1, effort="low")
    assert json.loads(out) == {"p1": {"title": "Auth", "summary": "Signs people in."}}
    req = fake_claude[-1]
    assert req["path"].startswith("/v1/messages") and req["beta"] == "server-side-fallback-2026-07-01"
    b = req["body"]
    assert b["model"] == "claude-opus-5-5" and b["fallbacks"] == "default" and b["output_config"] == {"effort": "low"}
    assert b["system"].startswith("You describe code.") and "JSON" in b["system"]
    assert b["messages"] == [{"role": "user", "content": "Name p1."}]
    assert "temperature" not in b and "thinking" not in b

    assert "".join(llm.chat_stream(msgs)) == "Login is handled in auth.py [1]."
    assert fake_claude[-1]["body"]["stream"] is True and fake_claude[-1]["body"]["max_tokens"] == 64000

    llm.save_settings({"anthropic_model": "claude-haiku-5-5"})
    llm.chat(msgs)
    assert "fallbacks" not in fake_claude[-1]["body"] and fake_claude[-1]["beta"] is None   # Haiku has no server-side fallback

    assert c.post("/api/settings/check").json() == {"ok": True, "message": "Connected to Claude (claude-haiku-5-5)."}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-bad")
    assert c.post("/api/settings/check").json() == {"ok": False, "message": "That API key was rejected."}


def test_model_prompts_address_anyone_reading_the_code_not_a_new_team_member(monkeypatch):
    """The tool is for anyone who wants to understand a repository, so no prompt may frame the reader as a newcomer."""
    from repo_atlas import describe, llm, retrieve
    sent = []
    monkeypatch.setattr(llm, "chat", lambda messages, **kw: sent.extend(messages) or "{}")
    describe._ask({"owner": "o", "name": "r"}, "", {"p1": "path: app"}, "en", "top-level areas")
    prompts = [m["content"] for m in sent] + list(retrieve.SYSTEM.values())
    assert len(prompts) == 4
    for text in prompts:
        for phrase in ("joined the team", "new hire", "first day", "onboard", "새로 합류", "신입", "첫날"):
            assert phrase not in text.lower(), phrase


def test_an_ollama_model_named_without_a_tag_is_found(env, monkeypatch):
    """`ollama pull qwen2.5-coder` lists the model as qwen2.5-coder:latest, and Ollama accepts either name, so
    ATLAS_CHAT_MODEL=qwen2.5-coder must not leave the app without a model."""
    _, llm, _ = env
    from repo_atlas import config
    monkeypatch.setattr(llm, "models", lambda refresh=False: ["qwen2.5-coder:latest", "llama3:8b", "nomic-embed-text:latest"])
    monkeypatch.setattr(config, "CHAT_MODEL", "qwen2.5-coder")
    assert llm.provider() == "ollama" and llm.pick_chat_model() == "qwen2.5-coder:latest"
    monkeypatch.setattr(config, "CHAT_MODEL", "llama3:8b")
    assert llm.pick_chat_model() == "llama3:8b"
    monkeypatch.setattr(config, "CHAT_MODEL", "llama3")   # only llama3:8b is installed, not llama3:latest
    assert llm.pick_chat_model() is None and llm.provider() == "none"
    llm.save_settings({"ollama_model": "qwen2.5-coder"})
    assert llm.pick_chat_model() == "qwen2.5-coder:latest"


class FakeOllama(BaseHTTPRequestHandler):
    lines: list = []   # what a streamed /api/chat sends, one JSON object per line

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if body.get("stream"):
            data = "".join(json.dumps(line) + "\n" for line in FakeOllama.lines).encode()
        else:   # the one-token check for whether thinking can be turned off
            data = json.dumps({"message": {"role": "assistant", "content": "o"}, "done": True}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/x-ndjson")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_an_ollama_failure_in_the_middle_of_an_answer_is_reported(env, monkeypatch):
    """Once Ollama has started streaming it can no longer change the status code, so a failure after that (the model
    ran out of memory, its runner stopped) comes as a line of its own, {"error": "..."}. Skipping that line left Ask
    with a cut-off or empty answer and no sign that anything had gone wrong."""
    _, llm, _ = env
    from repo_atlas import config, retrieve
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "OLLAMA_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(llm, "models", lambda refresh=False: ["llama3:8b"])
    monkeypatch.setattr(llm, "_think", {})
    msgs = [{"role": "user", "content": "How does login work?"}]
    try:
        FakeOllama.lines = [{"message": {"content": "Login is "}, "done": False},
                            {"message": {"content": "in auth.py [1]."}, "done": True}]
        assert "".join(llm.chat_stream(msgs)) == "Login is in auth.py [1]."

        FakeOllama.lines = [{"message": {"content": "Login is "}, "done": False},
                            {"error": "model runner has unexpectedly stopped"}]
        got = []
        with pytest.raises(RuntimeError, match="model runner has unexpectedly stopped"):
            for piece in llm.chat_stream(msgs):
                got.append(piece)
        assert got == ["Login is "]

        # what Ask sends the screen: the text so far, then an error it shows, then done
        monkeypatch.setattr(retrieve, "gather", lambda *a, **kw: [])
        monkeypatch.setattr(retrieve, "code_words", lambda question: "")
        monkeypatch.setattr(retrieve, "repo_map", lambda rid: "")
        events = list(retrieve.ask("o__r", "How does login work?"))
        assert [e["type"] for e in events] == ["sources", "delta", "error", "done"]
        assert "model runner has unexpectedly stopped" in events[2]["message"]
    finally:
        server.shutdown()


def test_ollama_host_is_read_the_way_ollama_reads_it(tmp_path):
    """OLLAMA_HOST=0.0.0.0 is how Ollama is told to listen on every address. Ollama reads a bare host as http on
    port 11434; read as a URL it meant port 80 on 0.0.0.0, and Ollama looked unreachable."""
    import subprocess
    import sys
    from repo_atlas import config
    assert config._ollama_address("") == "http://127.0.0.1:11434"
    assert config._ollama_address("0.0.0.0") == "http://127.0.0.1:11434"
    assert config._ollama_address("0.0.0.0:8080") == "http://127.0.0.1:8080"
    assert config._ollama_address("[::]:11434") == "http://127.0.0.1:11434"
    assert config._ollama_address("localhost") == "http://localhost:11434"
    assert config._ollama_address("192.168.1.20:11500") == "http://192.168.1.20:11500"
    assert config._ollama_address("::1") == "http://[::1]:11434"
    assert config._ollama_address("[::1]:11500") == "http://[::1]:11500"
    assert config._ollama_address("http://gpu-box:8000") == "http://gpu-box:8000"   # a URL is used as written
    assert config._ollama_address("https://ollama.example") == "https://ollama.example"

    def started_with(**env):
        base = {k: v for k, v in os.environ.items() if k not in ("ATLAS_OLLAMA_URL", "OLLAMA_HOST")}
        out = subprocess.run([sys.executable, "-c", "from repo_atlas import config; print(config.OLLAMA_URL)"],
                             env={**base, "ATLAS_DATA": str(tmp_path), **env}, capture_output=True, text=True, check=True)
        return out.stdout.strip()

    assert started_with() == "http://127.0.0.1:11434"
    assert started_with(OLLAMA_HOST="0.0.0.0") == "http://127.0.0.1:11434"
    assert started_with(OLLAMA_HOST="0.0.0.0", ATLAS_OLLAMA_URL="http://gpu-box:11434") == "http://gpu-box:11434"
