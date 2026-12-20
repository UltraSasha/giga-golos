"""Первый запуск: закачка, докачка, суммы, распаковка, готовность.

Сеть — свой http.server на 127.0.0.1, среда — во временной папке.
venv и pip не запускаются: эти шаги подменены.
"""
import hashlib
import http.server
import io
import json
import random
import tarfile
import threading

import pytest

from pisar import runtime

MODEL_FILES = {"v9.yaml": b"model: tiny\n", "v9_encoder.onnx": random.Random(1).randbytes(300_000)}
VAD = b"silero" * 1000


def _tar(files, top="tiny-model", extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        d = tarfile.TarInfo(top)
        d.type = tarfile.DIRTYPE
        tf.addfile(d)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info, data in extra or ():
            tf.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class Server:
    """Отдаёт файлы из словаря; умеет Range и обрыв на середине."""

    def __init__(self):
        self.files = {}
        self.cut = {}          # путь -> сколько байт отдать и закрыть соединение
        self.ranges = []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                data = srv.files.get(self.path)
                if data is None:
                    self.send_error(404)
                    return
                start = 0
                rng = self.headers.get("Range")
                srv.ranges.append(rng)
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                cut = srv.cut.pop(self.path, None)
                if cut is not None:
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


@pytest.fixture
def env(tmp_path, monkeypatch, server):
    """Среда во tmp: свой манифест, requirements, без venv/pip и без /opt."""
    archive = _tar(MODEL_FILES)
    server.files["/model.tar.gz"] = archive
    server.files["/vad.onnx"] = VAD
    manifest = {
        "version": 1,
        "pip_mb": 45,
        "model": {
            "url": server.url + "/model.tar.gz", "sha256": _sha(archive), "size": len(archive),
            "format": "tar.gz", "dir": "tiny-model",
            "files": {n: {"size": len(d), "sha256": _sha(d)} for n, d in MODEL_FILES.items()},
        },
        "vad": {"url": server.url + "/vad.onnx", "sha256": _sha(VAD), "size": len(VAD),
                "file": "silero_vad.onnx"},
    }
    mpath = tmp_path / "runtime.json"
    mpath.write_text(json.dumps(manifest))
    req = tmp_path / "requirements-runtime.txt"
    req.write_text("numpy==1.0\n")
    data = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setattr(runtime, "manifest_path", lambda: mpath)
    monkeypatch.setattr(runtime, "requirements_path", lambda: req)
    monkeypatch.setattr(runtime, "LEGACY_MODEL_DIRS", (str(tmp_path / "opt-model"),))
    monkeypatch.setattr(runtime, "RETRIES", 0)
    monkeypatch.setattr(runtime, "RETRY_PAUSE", 0)
    calls = []

    def fake_venv(progress, cancel):
        calls.append("venv")
        py = runtime.venv_python()
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("#!/bin/sh\n")

    def fake_pip(progress, cancel):
        calls.append("pip")
        progress("Ставлю библиотеки: Collecting numpy", 0, 0)

    monkeypatch.setattr(runtime, "step_venv", fake_venv)
    monkeypatch.setattr(runtime, "step_pip", fake_pip)

    class E:
        pass
    e = E()
    e.manifest, e.mpath, e.req, e.data, e.calls, e.archive = manifest, mpath, req, data, calls, archive
    e.tmp = tmp_path

    def save(m):
        mpath.write_text(json.dumps(m))
    e.save = save
    return e


def test_paths_follow_xdg(env):
    assert runtime.runtime_dir() == env.data / "giga-golos"
    assert runtime.ready_file() == env.data / "giga-golos" / "ready.json"
    assert runtime.venv_python() == env.data / "giga-golos" / "venv" / "bin" / "python"
    e = runtime.env_for_daemon()
    assert e["PISAR_MODEL_DIR"] == str(env.data / "giga-golos" / "model")
    assert e["PYTHONPYCACHEPREFIX"].endswith("giga-golos/pycache")


def test_plan_counts_everything_at_first(env):
    p = runtime.plan()
    assert p.venv and p.pip and p.model and p.vad
    assert p.model_from is None and p.vad_from is None
    assert p.download_bytes == len(env.archive) + len(VAD) + 45 * runtime.MB
    assert "Нужно скачать около 46 МБ: модель распознавания и библиотеки. Это один раз." == p.describe()


def test_setup_downloads_unpacks_and_marks_ready(env):
    assert not runtime.ready()
    seen = []
    runtime.setup(lambda s, d, t: seen.append(s))
    assert runtime.ready()
    for name, data in MODEL_FILES.items():
        assert (runtime.model_dir() / name).read_bytes() == data
    assert (runtime.model_dir() / "silero_vad.onnx").read_bytes() == VAD
    assert env.calls == ["venv", "pip"]
    assert "Скачиваю модель распознавания" in seen and seen[-1] == "Готово"
    # Ни архива, ни .part, ни временных папок не остаётся.
    left = sorted(p.name for p in runtime.runtime_dir().iterdir())
    assert left == [".setup.lock", "model", "ready.json", "venv"]
    # Второй раз ничего не делается.
    assert runtime.plan().nothing


def test_break_in_the_middle_then_resume(env, server):
    server.cut["/model.tar.gz"] = 100_000
    with pytest.raises(runtime.RuntimeSetupError, match="Не удалось скачать: нет связи"):
        runtime.setup()
    assert not runtime.ready()
    part = runtime.runtime_dir() / "tiny-model.tar.gz.part"
    assert part.exists() and part.stat().st_size == 100_000
    assert not (runtime.model_dir() / "v9.yaml").exists()
    assert runtime.read_state().get("version") is None
    # Следующий запуск докачивает с места обрыва; .part за готовое не принят.
    runtime.setup()
    assert runtime.ready()
    assert server.ranges[-2] == "bytes=100000-"
    assert not part.exists()


def test_bad_part_is_never_taken_for_done(env, server):
    # Недокачанный «мусор» той же длины, что и архив: сумма не сойдётся.
    d = runtime.runtime_dir()
    d.mkdir(parents=True)
    part = d / "tiny-model.tar.gz.part"
    part.write_bytes(b"x" * len(env.archive))
    with pytest.raises(runtime.RuntimeSetupError, match="сумма не сходится"):
        runtime.setup()
    assert not part.exists()
    assert not runtime.ready()
    runtime.setup()
    assert runtime.ready()


def test_wrong_sum_deletes_file(env):
    m = env.manifest
    m["vad"]["sha256"] = "0" * 64
    env.save(m)
    with pytest.raises(runtime.RuntimeSetupError, match="Файл повреждён: сумма не сходится"):
        runtime.setup()
    vad = runtime.model_dir() / "silero_vad.onnx"
    assert not vad.exists() and not vad.with_name("silero_vad.onnx.part").exists()
    assert not runtime.ready()


def test_retry_resumes_inside_one_run(env, server, monkeypatch):
    monkeypatch.setattr(runtime, "RETRIES", 2)
    server.cut["/model.tar.gz"] = 50_000
    runtime.setup()
    assert runtime.ready()
    assert "bytes=50000-" in server.ranges


@pytest.mark.parametrize("name", ["/etc/evil", "tiny-model/../../evil", "other/file"])
def test_dangerous_tar_path_is_refused(env, server, name):
    info = tarfile.TarInfo(name)
    info.size = 4
    archive = _tar(MODEL_FILES, extra=[(info, b"evil")])
    m = env.manifest
    server.files["/model.tar.gz"] = archive
    m["model"].update(sha256=_sha(archive), size=len(archive))
    env.save(m)
    with pytest.raises(runtime.RuntimeSetupError, match="Архив модели"):
        runtime.setup()
    assert not runtime.ready()
    assert not (env.tmp / "evil").exists() and not (env.data / "evil").exists()
    # Ничего из архива не попало в папку модели.
    assert not (runtime.model_dir() / "v9.yaml").exists()


def test_symlink_in_tar_is_refused(env, server):
    link = tarfile.TarInfo("tiny-model/link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    archive = _tar(MODEL_FILES, extra=[(link, None)])
    m = env.manifest
    server.files["/model.tar.gz"] = archive
    m["model"].update(sha256=_sha(archive), size=len(archive))
    env.save(m)
    with pytest.raises(runtime.RuntimeSetupError, match="ссылка"):
        runtime.setup()
    assert not (runtime.model_dir() / "link").exists()


def test_version_change_makes_not_ready_but_no_redownload(env, server):
    runtime.setup()
    assert runtime.ready()
    m = env.manifest
    m["version"] = 2
    env.save(m)
    assert not runtime.ready()
    p = runtime.plan()
    assert p.nothing and p.download_bytes == 0
    n = len(server.ranges)
    runtime.setup()
    assert runtime.ready() and len(server.ranges) == n


def test_requirements_change_reinstalls_only_libraries(env, server):
    runtime.setup()
    env.req.write_text("numpy==2.0\n")
    assert not runtime.ready()
    p = runtime.plan()
    assert p.pip and not p.venv and not p.model and not p.vad
    assert p.download_bytes == 45 * runtime.MB
    n = len(server.ranges)
    runtime.setup()
    assert runtime.ready() and len(server.ranges) == n
    assert env.calls == ["venv", "pip", "pip"]


def test_not_ready_without_venv_or_model(env):
    runtime.setup()
    (runtime.model_dir() / "v9_encoder.onnx").unlink()
    assert not runtime.ready()
    runtime.setup()
    assert runtime.ready()
    runtime.venv_python().unlink()
    assert not runtime.ready()


def test_reuses_model_from_install_sh(env, server):
    opt = env.tmp / "opt-model"
    opt.mkdir()
    for name, data in MODEL_FILES.items():
        (opt / name).write_bytes(data)
    (opt / "silero_vad.onnx").write_bytes(VAD)
    p = runtime.plan()
    assert p.model_from == opt and p.vad_from == opt / "silero_vad.onnx"
    assert p.download_bytes == 45 * runtime.MB
    runtime.setup()
    assert runtime.ready()
    assert server.ranges == []            # ничего не качали
    enc = runtime.model_dir() / "v9_encoder.onnx"
    assert enc.is_symlink() and enc.resolve() == (opt / "v9_encoder.onnx").resolve()


def test_reuse_refused_when_sum_differs(env, server):
    opt = env.tmp / "opt-model"
    opt.mkdir()
    for name, data in MODEL_FILES.items():
        (opt / name).write_bytes(data)
    # Того же размера, но другое содержимое.
    (opt / "v9_encoder.onnx").write_bytes(b"F" * len(MODEL_FILES["v9_encoder.onnx"]))
    runtime.setup()
    assert runtime.ready()
    assert None in server.ranges          # модель скачана
    assert not (runtime.model_dir() / "v9_encoder.onnx").is_symlink()


def test_cancel_keeps_part_and_not_ready(env, server):
    cancel = threading.Event()

    def progress(stage, done, total):
        if stage.startswith("Скачиваю модель") and done > 0:
            cancel.set()
    with pytest.raises(runtime.SetupCancelled):
        runtime.setup(progress, cancel)
    assert not runtime.ready()
    assert (runtime.runtime_dir() / "tiny-model.tar.gz.part").exists()


def test_http_error_is_readable(env):
    m = env.manifest
    m["vad"]["url"] = m["vad"]["url"].replace("vad.onnx", "missing")
    env.save(m)
    with pytest.raises(runtime.RuntimeSetupError, match="сервер ответил 404"):
        runtime.setup()


def test_no_connection(env):
    m = env.manifest
    m["model"]["url"] = "http://127.0.0.1:9/model.tar.gz"   # порт discard: отказ
    env.save(m)
    with pytest.raises(runtime.RuntimeSetupError, match="нет связи"):
        runtime.setup()
    assert not runtime.ready()


def test_cli_check_and_env(env, capsys):
    assert runtime.main(["check"]) == 1
    runtime.setup()
    assert runtime.main(["check"]) == 0
    assert runtime.main(["env"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"PISAR_MODEL_DIR={runtime.model_dir()}" in out


def test_real_manifest_is_consistent():
    m = json.loads((runtime.ROOT / "assets" / "runtime.json").read_text())
    assert isinstance(m["version"], int)
    for key in ("model", "vad"):
        assert m[key]["url"].startswith("https://")
        assert len(m[key]["sha256"]) == 64 and m[key]["size"] > 0
    assert m["model"]["format"] == "tar.gz" and m["model"]["dir"]
    assert any(n.endswith(".yaml") for n in m["model"]["files"])
    # Детектор голоса тот же, что сверяет pisar/vad.py.
    from pisar import vad
    assert m["vad"]["sha256"] == vad.SHA256 and m["vad"]["file"] == vad.FILE
    assert (runtime.ROOT / "requirements-runtime.txt").exists()
