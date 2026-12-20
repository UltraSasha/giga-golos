"""Тесты pisar.local_brain. Настоящих llama-server и модели нет: только подделки."""
import hashlib
import http.client
import io
import json
import os
import stat
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pisar import config, llm, local_brain

FAKE_SERVER = '''#!{py}
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
a = sys.argv[1:]
port = int(a[a.index("--port") + 1]); key = a[a.index("--api-key") + 1]
open({argsfile!r}, "w").write(json.dumps(a))
class H(BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def reply(self, code, obj):
        d = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_GET(self):
        self.reply(200, {{"status": "ok"}}) if self.path == "/health" else self.reply(404, {{}})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); self.rfile.read(n)
        if self.headers.get("Authorization") != "Bearer " + key:
            return self.reply(401, {{"error": {{"message": "bad key"}}}})
        self.reply(200, {{"choices": [{{"message": {{"content": "из фейка"}}}}]}})
HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PISAR_LLAMA_SERVER", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)   # настоящий llama-server из PATH нам не нужен
    yield tmp_path
    local_brain.stop()


@pytest.fixture
def fake_engine(env, monkeypatch):
    script = env / "fake-llama-server"
    argsfile = env / "args.json"
    script.write_text(FAKE_SERVER.format(py=sys.executable, argsfile=str(argsfile)))
    script.chmod(0o755)
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(script))
    os.makedirs(local_brain.brain_dir(), exist_ok=True)
    with open(local_brain.model_path(), "wb") as f:
        f.write(b"x")
    return argsfile


# ── сервер

def test_engine_env_override(env, monkeypatch):
    assert local_brain.engine_path() is None
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(env / "нет"))
    assert local_brain.engine_path() is None
    p = env / "e"
    p.write_text("")
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(p))
    assert local_brain.engine_path() == str(p)


def test_engine_from_path(env, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/llama-server")
    assert local_brain.engine_path() == "/usr/bin/llama-server"


def test_start_chat_stop(fake_engine):
    assert not local_brain.running()
    ticks = []
    local_brain.ensure_started(ticks.append, threading.Event())
    assert local_brain.running()
    args = json.loads(fake_engine.read_text())
    assert args[args.index("-m") + 1] == local_brain.model_path()
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("-c") + 1] == "2048"
    assert int(args[args.index("-t") + 1]) >= 1
    assert local_brain.api_key() == args[args.index("--api-key") + 1] and len(local_brain.api_key()) >= 16
    assert local_brain.endpoint() == f"http://127.0.0.1:{args[args.index('--port') + 1]}/v1"

    prof = {"url": local_brain.endpoint(), "model": "local", "reasoning_effort": False}
    assert llm.chat("привет", "p", prof, local_brain.api_key()) == "из фейка"
    with pytest.raises(llm.LLMError, match="не принял ключ"):
        llm.chat("привет", "p", prof, "wrong")

    # повторный вызов не запускает второй процесс
    pid = local_brain._proc.pid
    local_brain.ensure_started(ticks.append, threading.Event())
    assert local_brain._proc.pid == pid

    local_brain.stop()
    assert not local_brain.running()
    with pytest.raises(llm.LLMError, match="нет связи"):
        llm.chat("a", "p", prof, local_brain.api_key())


def test_idle_timer_stops_server(fake_engine, monkeypatch):
    monkeypatch.setattr(local_brain, "IDLE_STOP", 0.5)
    local_brain.ensure_started(lambda s: None, threading.Event())
    assert local_brain.running()
    time.sleep(0.3)
    local_brain.touch()          # сбрасывает отсчёт
    time.sleep(0.35)
    assert local_brain.running()
    time.sleep(0.6)
    assert not local_brain.running()


def test_start_without_model(fake_engine):
    os.remove(local_brain.model_path())
    with pytest.raises(local_brain.LocalBrainError, match="не скачана"):
        local_brain.ensure_started(lambda s: None, threading.Event())


def test_start_without_engine(env):
    with pytest.raises(local_brain.LocalBrainError, match="движок"):
        local_brain.ensure_started(lambda s: None, threading.Event())


def test_crash_on_start(env, monkeypatch):
    script = env / "bad"
    script.write_text("#!/bin/sh\necho oops\nexit 3\n")
    script.chmod(0o755)
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(script))
    os.makedirs(local_brain.brain_dir())
    open(local_brain.model_path(), "wb").close()
    with pytest.raises(local_brain.LocalBrainError, match="упала"):
        local_brain.ensure_started(lambda s: None, threading.Event())
    assert "oops" in open(local_brain.log_path()).read()


def test_start_timeout_and_progress(env, monkeypatch):
    script = env / "slow"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(script))
    monkeypatch.setattr(local_brain, "START_TIMEOUT", 2.3)
    os.makedirs(local_brain.brain_dir())
    open(local_brain.model_path(), "wb").close()
    ticks = []
    with pytest.raises(local_brain.LocalBrainError, match="не поднялась"):
        local_brain.ensure_started(ticks.append, threading.Event())
    assert ticks[:2] == [1, 2]
    assert not local_brain.running()


def test_start_cancel(env, monkeypatch):
    script = env / "slow"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("PISAR_LLAMA_SERVER", str(script))
    os.makedirs(local_brain.brain_dir())
    open(local_brain.model_path(), "wb").close()
    cancel = threading.Event()
    threading.Timer(0.4, cancel.set).start()
    with pytest.raises(local_brain.Cancelled):
        local_brain.ensure_started(lambda s: None, cancel)


def test_memory():
    total, avail = local_brain.memory()
    assert total > 0 and 0 < avail <= total
    assert local_brain.RECOMMENDED_RAM == 8 << 30


# ── загрузка: локальный http.server с поддельными файлами

class Files:
    """Отдаёт files {путь: bytes}; понимает Range; считает запросы."""

    def __init__(self, files):
        self.files, self.log = files, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = outer.files.get(self.path)
                outer.log.append((self.path, self.headers.get("Range")))
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                start = int(rng.split("=")[1].rstrip("-")) if rng else 0
                if start >= len(data):
                    self.send_response(416)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206 if rng else 200)
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                self.wfile.write(data[start:])

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def make_tar(inner="llama-b0/llama-server"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        body = b"#!/bin/sh\necho hi\n"
        ti = tarfile.TarInfo(inner)
        ti.size = len(body)
        ti.mode = 0o644   # нет бита исполнения: download() обязан его выставить
        t.addfile(ti, io.BytesIO(body))
    return buf.getvalue()


@pytest.fixture
def dl(env, monkeypatch):
    model = os.urandom(200_000)
    engine = make_tar()
    srv = Files({"/model": model, "/engine.tgz": engine})
    sha = lambda b: hashlib.sha256(b).hexdigest()
    monkeypatch.setattr(local_brain, "MODEL_URLS", [srv.base + "/model"])
    monkeypatch.setattr(local_brain, "MODEL_SHA256", sha(model))
    monkeypatch.setattr(local_brain, "MODEL_BYTES", len(model))
    monkeypatch.setattr(local_brain, "ENGINE_URL", srv.base + "/engine.tgz")
    monkeypatch.setattr(local_brain, "ENGINE_SHA256", sha(engine))
    monkeypatch.setattr(local_brain, "ENGINE_BYTES", len(engine))
    yield types.SimpleNamespace(srv=srv, model=model, engine=engine)
    srv.close()


import types  # noqa: E402


def test_download_ok(dl):
    events = []
    assert not local_brain.downloaded()
    local_brain.download(lambda *a: events.append(a), threading.Event())
    assert local_brain.downloaded()
    assert open(local_brain.model_path(), "rb").read() == dl.model
    exe = local_brain.engine_path()
    assert exe and exe.endswith("llama-server") and os.stat(exe).st_mode & stat.S_IXUSR
    assert not os.path.exists(local_brain.model_path() + ".part")
    stages = {e[0] for e in events}
    assert {"engine", "model", "verify", "unpack", "done"} <= stages
    assert events[-1] == ("done", 1, 1)
    # повторный вызов ничего не качает
    n = len(dl.srv.log)
    local_brain.download(lambda *a: None, threading.Event())
    assert len(dl.srv.log) == n


def test_download_bad_sha(dl, monkeypatch):
    monkeypatch.setattr(local_brain, "MODEL_SHA256", "0" * 64)
    with pytest.raises(local_brain.LocalBrainError, match="контрольная сумма"):
        local_brain.download(lambda *a: None, threading.Event())
    assert not os.path.exists(local_brain.model_path())
    assert not os.path.exists(local_brain.model_path() + ".part")   # битое не докачивают
    assert not local_brain.downloaded()


def test_download_bad_engine_sha(dl, monkeypatch):
    monkeypatch.setattr(local_brain, "ENGINE_SHA256", "f" * 64)
    with pytest.raises(local_brain.LocalBrainError, match="контрольная сумма"):
        local_brain.download(lambda *a: None, threading.Event())
    assert local_brain.engine_path() is None


def test_download_resume(dl):
    os.makedirs(local_brain.brain_dir(), exist_ok=True)
    part = local_brain.model_path() + ".part"
    with open(part, "wb") as f:
        f.write(dl.model[:50_000])
    local_brain.download(lambda *a: None, threading.Event())
    assert ("/model", "bytes=50000-") in dl.srv.log
    assert open(local_brain.model_path(), "rb").read() == dl.model


def test_download_fallback_mirror(dl, monkeypatch):
    monkeypatch.setattr(local_brain, "MODEL_URLS", [dl.srv.base + "/missing", dl.srv.base + "/model"])
    local_brain.download(lambda *a: None, threading.Event())
    assert local_brain.downloaded()
    assert [p for p, _ in dl.srv.log if p.startswith("/m")][:2] == ["/missing", "/model"]


def test_download_all_sources_fail(dl, monkeypatch):
    monkeypatch.setattr(local_brain, "MODEL_URLS", [dl.srv.base + "/a", dl.srv.base + "/b"])
    with pytest.raises(local_brain.LocalBrainError, match="не удалось скачать"):
        local_brain.download(lambda *a: None, threading.Event())


def test_download_cancel(dl):
    cancel = threading.Event()

    def prog(stage, got, total):
        if stage == "model":
            cancel.set()
    with pytest.raises(local_brain.Cancelled):
        local_brain.download(prog, cancel)
    assert not local_brain.downloaded()


def test_download_too_big(dl, monkeypatch):
    monkeypatch.setattr(local_brain, "MODEL_BYTES", len(dl.model) - 1)
    with pytest.raises(local_brain.LocalBrainError):
        local_brain.download(lambda *a: None, threading.Event())


def test_download_no_space(dl, monkeypatch):
    class U:
        free = 1 << 20
    monkeypatch.setattr("shutil.disk_usage", lambda p: U)
    with pytest.raises(local_brain.LocalBrainError, match="мало места"):
        local_brain.download(lambda *a: None, threading.Event())


def test_remove(dl):
    local_brain.download(lambda *a: None, threading.Event())
    local_brain.remove()
    assert not os.path.exists(local_brain.brain_dir()) and not local_brain.downloaded()
