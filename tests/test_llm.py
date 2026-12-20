"""Тесты pisar.llm против поддельного OpenAI-совместимого сервера (http.server в потоке)."""
import json
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pisar import llm


class Fake:
    """Сервер в потоке. responder(req) -> (status, obj_or_str, delay)."""

    def __init__(self):
        self.requests = []
        self.responder = lambda req: (200, {"choices": [{"message": {"content": "ответ"}}]}, 0)
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                req = {"method": self.command, "path": self.path, "headers": dict(self.headers),
                       "body": json.loads(raw) if raw else None}
                fake.requests.append(req)
                status, obj, delay = fake.responder(req)
                end = time.monotonic() + delay
                while time.monotonic() < end:
                    time.sleep(0.02)
                data = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            do_GET = do_POST = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def profile(self, **kw):
        return {"url": self.url, "model": "m", "headers": {}, "params": {}, "timeout": 5,
                "reasoning_effort": True, **kw}


@pytest.fixture
def srv():
    s = Fake()
    yield s
    s.httpd.shutdown()
    s.httpd.server_close()


@pytest.fixture(autouse=True)
def reset_flag():
    llm._send_reasoning_effort = True
    yield
    llm._send_reasoning_effort = True


def ok(text):
    return 200, {"choices": [{"message": {"content": text}}]}, 0


# ── адреса

@pytest.mark.parametrize("url,want", [
    ("https://api.x.com/v1", "https://api.x.com/v1/chat/completions"),
    ("https://api.x.com/v1/", "https://api.x.com/v1/chat/completions"),
    ("  http://h:8080/v1/chat/completions  ", "http://h:8080/v1/chat/completions"),
    ("http://h/v1/chat/completions/", "http://h/v1/chat/completions"),
    ("http://h", "http://h/chat/completions"),
    ("HTTP://h/V1/Chat/Completions", "http://h/V1/Chat/Completions"),
])
def test_completions_url(url, want):
    assert llm.completions_url(url) == want


@pytest.mark.parametrize("url", ["", "ftp://h/v1", "h/v1", "http://h/v1?x=1", "http://h/v1#a",
                                 "http://u:p@h/v1", "http://u@h/v1", "http://h:abc/v1", "http://h/v1?"])
def test_completions_url_rejects(url):
    with pytest.raises(llm.LLMError):
        llm.completions_url(url)


def test_models_url():
    assert llm.models_url("https://a.b/v1") == "https://a.b/v1/models"
    assert llm.models_url("https://a.b/v1/chat/completions") == "https://a.b/v1/models"


@pytest.mark.parametrize("url,want", [
    ("https://example.com/v1", False),          # https всегда безопасен
    ("http://example.com/v1", True),
    ("http://8.8.8.8/v1", True),
    ("http://127.0.0.1:1/v1", False),
    ("http://localhost:1/v1", False),
    ("http://[::1]:1/v1", False),
    ("http://10.1.2.3/v1", False),
    ("http://172.16.0.1/v1", False),
    ("http://172.31.255.1/v1", False),
    ("http://172.32.0.1/v1", True),
    ("http://172.15.0.1/v1", True),
    ("http://192.168.1.5/v1", False),
    ("http://192.169.1.5/v1", True),
    ("http://100.64.0.1/v1", False),
    ("http://100.127.255.255/v1", False),
    ("http://100.128.0.1/v1", True),
    ("http://100.63.0.1/v1", True),
    ("http://nas.local/v1", False),
    ("http://NAS.LOCAL/v1", False),
    ("http://[fe80::1]/v1", False),
    ("http://[fd12:3456::1]/v1", False),
    ("http://[2001:db8::1]/v1", True),
    ("мусор", False),
])
def test_is_insecure_remote(url, want):
    assert llm.is_insecure_remote(url) is want


# ── chat

def test_success_and_request_shape(srv):
    srv.responder = lambda r: ok("  Привет  ")
    assert llm.chat("текст", "промпт", srv.profile(), "k") == "Привет"
    r = srv.requests[0]
    assert r["path"] == "/v1/chat/completions"
    assert r["headers"]["Authorization"] == "Bearer k"
    assert "Transfer-Encoding" not in r["headers"] and "Content-Length" in r["headers"]
    assert r["body"]["messages"] == [{"role": "system", "content": "промпт"},
                                     {"role": "user", "content": "текст"}]
    assert r["body"]["model"] == "m"
    assert r["body"]["reasoning_effort"] == "none"


def test_non_latin_key(srv):
    with pytest.raises(llm.LLMError, match="недопустимые символы"):
        llm.chat("a", "p", srv.profile(), "ключ")
    assert not srv.requests


def test_no_key_no_authorization(srv):
    llm.chat("a", "p", srv.profile(), "")
    assert "Authorization" not in srv.requests[0]["headers"]


def test_think_stripped(srv):
    srv.responder = lambda r: ok("<think>размышляю\nещё</think>\n\nГотово. ")
    assert llm.chat("a", "p", srv.profile(), "") == "Готово."


def test_headers_params_extra(srv):
    prof = srv.profile(headers={"X-Org": "42", "authorization": "Token zzz"},
                       params={"temperature": 0.9, "top_p": 0.5})
    llm.chat("a", "p", prof, "ignored", extra={"temperature": 0.3, "max_tokens": 7})
    r = srv.requests[0]
    assert r["headers"]["X-Org"] == "42"
    assert r["headers"]["authorization"] == "Token zzz"
    assert "Bearer" not in json.dumps(r["headers"])
    assert r["body"]["temperature"] == 0.3        # extra сильнее params
    assert r["body"]["top_p"] == 0.5
    assert r["body"]["max_tokens"] == 7


def test_reasoning_off_by_profile(srv):
    llm.chat("a", "p", srv.profile(reasoning_effort=False), "")
    assert "reasoning_effort" not in srv.requests[0]["body"]


def test_reasoning_retry_clears_flag(srv):
    def resp(r):
        if "reasoning_effort" in r["body"]:
            return 400, {"error": {"message": "unknown field reasoning_effort"}}, 0
        return ok("да")
    srv.responder = resp
    assert llm.chat("a", "p", srv.profile(), "") == "да"
    assert len(srv.requests) == 2 and llm._send_reasoning_effort is False
    llm.chat("a", "p", srv.profile(), "")
    assert len(srv.requests) == 3 and "reasoning_effort" not in srv.requests[2]["body"]


def test_reasoning_422_retry(srv):
    srv.responder = lambda r: (422, "bad", 0) if "reasoning_effort" in r["body"] else ok("x")
    assert llm.chat("a", "p", srv.profile(), "") == "x"


def test_reasoning_retry_fails_keeps_flag(srv):
    srv.responder = lambda r: (400, {"error": {"message": "bad request"}}, 0)
    with pytest.raises(llm.LLMError, match="ошибкой 400"):
        llm.chat("a", "p", srv.profile(), "")
    assert len(srv.requests) == 2 and llm._send_reasoning_effort is True


def test_no_retry_without_reasoning(srv):
    srv.responder = lambda r: (400, "x", 0)
    with pytest.raises(llm.LLMError):
        llm.chat("a", "p", srv.profile(reasoning_effort=False), "")
    assert len(srv.requests) == 1


def test_googleapis_never_gets_reasoning(monkeypatch):
    sent = []

    def fake_request(method, url, headers, data, timeout, cancel):
        sent.append(json.loads(data))
        return 200, json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    monkeypatch.setattr(llm, "_request", fake_request)
    prof = {"url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "g",
            "reasoning_effort": True}
    llm.chat("a", "p", prof, "k")
    assert "reasoning_effort" not in sent[0]


@pytest.mark.parametrize("status,body,fragment", [
    (401, {"error": {"message": "bad key"}}, "не принял ключ"),
    (402, "", "нет денег"),
    (403, "", "нет доступа"),
    (404, "", "проверьте поле «Адрес»"),
    (404, {"error": {"message": "This model is unavailable for free. The paid version is available now - use this slug instead: example/model"}}, "бесплатный вариант"),
    (404, {"error": {"message": "No endpoints found for example/model:free"}}, "модель недоступна"),
    (400, {"error": {"message": "The model `x` does not exist"}}, "модель недоступна"),
    (429, "", "слишком много запросов"),
    (500, "", "сбой (ошибка 500)"),
    (503, "", "сбой (ошибка 503)"),
    (400, {"error": {"message": "Country, region, or territory not supported"}}, "вашей страны"),
    (400, {"error": {"message": "You exceeded your current quota"}}, "нет денег"),
    (418, "", "ошибкой 418"),
])
def test_error_messages(srv, status, body, fragment):
    srv.responder = lambda r: (status, body, 0)
    with pytest.raises(llm.LLMError) as e:
        llm.chat("a", "p", srv.profile(reasoning_effort=False), "")
    assert fragment in str(e.value)


def test_server_message():
    assert llm.server_message('{"error":{"message":"m"}}') == "m"
    assert llm.server_message('{"error":"s"}') == "s"
    assert llm.server_message('{"message":"t"}') == "t"
    assert llm.server_message('[{"error":{"message":"arr"}}]') == "arr"
    assert llm.server_message("x" * 500) == "x" * 200


def test_bad_json_answer(srv):
    srv.responder = lambda r: (200, "не json", 0)
    with pytest.raises(llm.LLMError, match="непонятно"):
        llm.chat("a", "p", srv.profile(), "")


def test_timeout(srv):
    srv.responder = lambda r: (200, {}, 3)
    t0 = time.monotonic()
    with pytest.raises(llm.LLMError, match="не ответил за 1 секунд"):
        llm.chat("a", "p", srv.profile(reasoning_effort=False), "", timeout=1)
    assert time.monotonic() - t0 < 2.5


def test_connection_refused():
    with pytest.raises(llm.LLMError, match="нет связи с сервером"):
        llm.chat("a", "p", {"url": "http://127.0.0.1:1/v1", "model": "m"}, "")


def test_cancel(srv):
    srv.responder = lambda r: (200, {}, 5)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    t0 = time.monotonic()
    with pytest.raises(llm.LLMError, match="отменено"):
        llm.chat("a", "p", srv.profile(), "", cancel=cancel, timeout=10)
    assert time.monotonic() - t0 < 1.5


def test_cancel_already_set(srv):
    cancel = threading.Event()
    cancel.set()
    srv.responder = lambda r: (200, {}, 2)
    with pytest.raises(llm.LLMError, match="отменено"):
        llm.chat("a", "p", srv.profile(), "", cancel=cancel)


# ── модели

def test_list_models_filters(srv):
    ids = ["gpt-4o", "text-embedding-3-small", "whisper-1", "models/gemini-2.5-flash",
           "models/gemini-embedding-001", "dall-e-3", "tts-1", "omni-moderation-latest", "Llama-Guard-3",
           "qwen3", "gpt-4o-realtime", "gpt-image-1", "gpt-4o-search-preview"]
    srv.responder = lambda r: (200, {"data": [{"id": i} for i in ids]}, 0)
    got = llm.list_models(srv.profile(), "k")
    assert got == ["gpt-4o", "gemini-2.5-flash", "qwen3"]
    assert srv.requests[0]["path"] == "/v1/models" and srv.requests[0]["method"] == "GET"
    assert srv.requests[0]["headers"]["Authorization"] == "Bearer k"


def test_list_models_errors(srv):
    srv.responder = lambda r: (401, "", 0)
    with pytest.raises(llm.LLMError, match="ключ"):
        llm.list_models(srv.profile(), "k")
    srv.responder = lambda r: (200, {"nope": 1}, 0)
    with pytest.raises(llm.LLMError):
        llm.list_models(srv.profile(), "k")


def test_probe(srv):
    llm.probe(srv.profile(), "k")
    assert srv.requests[0]["body"]["messages"][1]["content"] == "ок"
    srv.responder = lambda r: (402, "", 0)
    with pytest.raises(llm.LLMError, match="нет денег"):
        llm.probe(srv.profile(reasoning_effort=False), "k")


# ── transform (pisar.brain пишется отдельно — подставляем заглушку)

@pytest.fixture
def fake_brain(monkeypatch):
    class BrainError(Exception):
        pass

    def check_length(answer, body):
        if len(answer) > max(4000, len(body) * 4):
            raise BrainError("слишком длинный ответ")

    mod = types.ModuleType("pisar.brain")
    mod.BrainError = BrainError
    mod.build_prompt = lambda cfg, command, selection: f"P[{command}|{selection}]"
    mod.check_length = check_length
    mod.looks_like_refusal = lambda a, b: "не могу" in a
    mod.user_message = lambda body, command, selection: f"U[{command}]{body}"
    mod.unwrap_answer = lambda a, body: a.strip()
    monkeypatch.setitem(sys.modules, "pisar.brain", mod)
    import pisar
    monkeypatch.setattr(pisar, "brain", mod, raising=False)
    from pisar import config
    monkeypatch.setattr(config, "get_key", lambda name: "key-" + name)
    return mod


def cfg_for(srv, **kw):
    return {"brain": "server", "brain_profile": "p", "profiles": {"p": srv.profile()}, **kw}


def test_transform_server(srv, fake_brain):
    srv.responder = lambda r: ok("чисто")
    status = []
    assert llm.transform(cfg_for(srv), "грязно", "сократи", False, status.append) == "чисто"
    assert status == ["Сокращаю…"]
    r = srv.requests[0]
    assert r["body"]["messages"][0]["content"] == "P[сократи|False]"
    assert r["body"]["messages"][1]["content"] == "U[сократи]грязно"
    assert r["headers"]["Authorization"] == "Bearer key-p"
    assert "max_tokens" not in r["body"]


def test_transform_refusal_and_length(srv, fake_brain):
    srv.responder = lambda r: ok("Я не могу")
    with pytest.raises(llm.LLMError, match="не по делу"):
        llm.transform(cfg_for(srv), "текст", None, False, lambda s: None)
    # с командой отказ не проверяем
    assert llm.transform(cfg_for(srv), "текст", "переведи", False, lambda s: None) == "Я не могу"
    srv.responder = lambda r: ok("я" * 5000)
    with pytest.raises(llm.LLMError, match="длинный"):
        llm.transform(cfg_for(srv), "текст", None, False, lambda s: None)


def test_transform_no_profile(srv, fake_brain):
    with pytest.raises(llm.LLMError, match="не выбран сервер"):
        llm.transform({"brain": "server", "brain_profile": "", "profiles": {}}, "t", None, False, lambda s: None)


def test_transform_local(srv, fake_brain, monkeypatch):
    from pisar import local_brain
    srv.responder = lambda r: ok("локально")
    calls = []
    monkeypatch.setattr(local_brain, "downloaded", lambda: True)
    monkeypatch.setattr(local_brain, "running", lambda: False)
    monkeypatch.setattr(local_brain, "ensure_started", lambda cb, c: (cb(5), calls.append("start")))
    monkeypatch.setattr(local_brain, "endpoint", lambda: srv.url)
    monkeypatch.setattr(local_brain, "api_key", lambda: "lk")
    monkeypatch.setattr(local_brain, "touch", lambda: calls.append("touch"))
    status = []
    out = llm.transform({"brain": "local"}, "текст", "исправь", True, status.append)
    assert out == "локально"
    assert status == ["Запускаю нейронку…", "Запускаю нейронку… 5 с", "Исправляю…"]
    b = srv.requests[0]["body"]
    assert b["temperature"] == 0.3 and b["max_tokens"] == 1024
    assert b["chat_template_kwargs"] == {"enable_thinking": False}
    assert srv.requests[0]["headers"]["Authorization"] == "Bearer lk"
    assert calls == ["start", "touch"]


def test_transform_local_not_downloaded(fake_brain, monkeypatch):
    from pisar import local_brain
    monkeypatch.setattr(local_brain, "downloaded", lambda: False)
    with pytest.raises(llm.LLMError, match="не скачана"):
        llm.transform({"brain": "local"}, "t", None, False, lambda s: None)


def test_completions_url_from_endpoint_urls():
    """Адрес метода, скопированный из документации, приводится к …/chat/completions."""
    assert llm.completions_url("https://api.example.com/v1/responses") == \
        "https://api.example.com/v1/chat/completions"
    assert llm.completions_url("http://h:8080/v1/completions/") == "http://h:8080/v1/chat/completions"
    assert llm.models_url("https://api.example.com/v1/responses") == "https://api.example.com/v1/models"
