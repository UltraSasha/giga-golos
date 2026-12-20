"""Клиент любого OpenAI-совместимого чат-API (облако, свой сервер, llama-server).

Никаких зашитых провайдеров: адрес, модель, заголовки и доп. поля запроса
берём из профиля настроек. Только стандартная библиотека.

Запрос идёт в рабочем потоке, а вызывающий ждёт кусками по 0,1 с: так отмену
(cancel.set()) и общий срок видно сразу, даже если сервер молчит и сокет
завис. На отмене просто рвём соединение.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import threading
import time
from urllib.parse import urlsplit

__all__ = ["LLMError", "completions_url", "models_url", "is_insecure_remote", "chat",
           "list_models", "probe", "transform", "describe_failure", "server_message"]

DEFAULT_TIMEOUT = 30.0
MAX_BODY = 8 << 20     # ответ больше 8 МБ — не чат, не читаем дальше
LOCAL_TIMEOUT = 120.0  # локальная модель на слабом ноутбуке думает долго

# reasoning_effort понимают не все серверы и отвечают на него 400. Шлём, пока
# кто-то один раз не отказался, и больше в этом сеансе не шлём.
_send_reasoning_effort = True

# Не чат-модели: эмбеддинги, речь, картинки и т. п. (тот же список, что в Windows-версии)
_NON_CHAT = re.compile(
    r"embed|whisper|tts|dall-e|moderation|image|audio|realtime|transcribe|search|guard|imagen|veo|aqa",
    re.IGNORECASE)


class LLMError(Exception):
    """Сообщение — причина человеческим языком, по-русски."""


# ── адреса

def _split(url: str):
    """Разбирает адрес; None, если это не http(s) без query, фрагмента и логина."""
    try:
        s = urlsplit((url or "").strip())
        _ = s.port  # заодно проверяет, что порт — число
    except ValueError:
        return None
    if s.scheme not in ("http", "https") or not s.hostname:
        return None
    if s.query or s.fragment or s.username is not None or s.password is not None or "?" in url or "#" in url:
        return None
    return s


# Хвосты адресов, которые люди копируют из документации сервисов вместо базового …/v1.
ENDPOINT_TAILS = ("/chat/completions", "/completions", "/responses", "/models", "/embeddings")


def _base_path(s) -> str:
    path = s.path.rstrip("/")
    for tail in ENDPOINT_TAILS:
        if path.lower().endswith(tail):
            return path[: -len(tail)]
    return path


def completions_url(url: str) -> str:
    """Принимает базовый адрес (…/v1) или полный адрес метода (…/chat/completions,
    …/responses и т. п.): запрос всегда идёт в …/chat/completions."""
    s = _split(url)
    if s is None:
        raise LLMError("адрес сервера неверный: нужен http:// или https:// без параметров после «?»")
    path = s.path.rstrip("/")
    if path.lower().endswith("/chat/completions"):
        return f"{s.scheme}://{s.netloc}{path}"
    return f"{s.scheme}://{s.netloc}{_base_path(s)}/chat/completions"


def models_url(url: str) -> str:
    s = _split(url)
    if s is None:
        raise LLMError("адрес сервера неверный: нужен http:// или https:// без параметров после «?»")
    return f"{s.scheme}://{s.netloc}{_base_path(s)}/models"


def is_insecure_remote(url: str) -> bool:
    """True, если текст и ключ пойдут по http за пределы этого компьютера и домашней сети."""
    try:
        s = urlsplit((url or "").strip())
        host = s.hostname
    except ValueError:
        return False
    if s.scheme != "http" or not host:
        return False
    host = host.lower().split("%")[0]
    if host == "localhost" or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True   # обычное имя в интернете
    if ip.is_loopback:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return not (ip in ipaddress.ip_network("10.0.0.0/8") or ip in ipaddress.ip_network("172.16.0.0/12")
                    or ip in ipaddress.ip_network("192.168.0.0/16") or ip in ipaddress.ip_network("100.64.0.0/10"))
    return not (ip.is_link_local or ip in ipaddress.ip_network("fc00::/7"))


# ── разбор ошибок сервера

def server_message(body) -> str:
    """Текст из {"error":{"message":…}} или {"message":…}; иначе начало тела."""
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    try:
        root = json.loads(body)
        if isinstance(root, list) and root:
            root = root[0]
        if isinstance(root, dict):
            err = root.get("error")
            if isinstance(err, str):
                return err
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                return err["message"]
            if isinstance(root.get("message"), str):
                return root["message"]
    except ValueError:
        pass
    return body[:200]


def describe_failure(status: int, body) -> str:
    """Что случилось, словами, по которым можно действовать (сырой текст сервера — не показываем)."""
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    m = (server_message(body) + " " + body).lower()
    if status == 402 or any(w in m for w in ("insufficient_quota", "quota", "billing", "balance", "credit", "payment")):
        return "на счету сервиса нет денег или не подключена оплата API (это отдельно от подписки вроде ChatGPT Plus)"
    if any(w in m for w in ("country", "region", "territory", "location")):
        return "сервис недоступен из вашей страны"
    if status == 401:
        return "сервис не принял ключ"
    if status == 403:
        return "у ключа нет доступа к этой модели или сервису"
    if "unavailable for free" in m or ("free" in m and "paid version" in m):
        return ("бесплатный вариант этой модели больше не доступен: выберите другую бесплатную "
                "модель («Загрузить список») или платную версию без «:free»")
    if "no endpoints found" in m or ("model" in m and "unavailable" in m) or ("model" in m and any(
            w in m for w in ("not found", "does not exist", "not exist", "not a valid model", "invalid model"))):
        return "модель недоступна для этого ключа, выберите другую"
    if status == 404:
        # Сервер не знает такого адреса — чаще всего лишний или неверный путь в поле «Адрес».
        return ("по этому адресу сервер не нашёл чат-API: проверьте поле «Адрес», обычно это "
                "базовый адрес вида https://сервис/…/v1")
    if status == 429:
        return "слишком много запросов, попробуйте через минуту"
    if status >= 500:
        return f"у сервиса сбой (ошибка {status}), попробуйте позже"
    return f"сервис ответил ошибкой {status}"


# ── HTTP с отменой

def _abort(holder: dict) -> None:
    conn = holder.get("conn")
    sock = getattr(conn, "sock", None)
    try:
        if sock is not None:
            sock.shutdown(2)   # будит recv в рабочем потоке
    except OSError:
        pass
    try:
        if conn is not None:
            conn.close()
    except OSError:
        pass


def _request(method: str, url: str, headers: dict, data: bytes | None, timeout: float,
             cancel: threading.Event | None) -> tuple[int, bytes]:
    s = _split(url)
    if s is None:
        raise LLMError("адрес сервера неверный")
    path = (s.path or "/")
    holder: dict = {}
    result: dict = {}
    done = threading.Event()

    def work():
        try:
            cls = http.client.HTTPSConnection if s.scheme == "https" else http.client.HTTPConnection
            # сокетный таймаут чуть больше общего срока: срок сторожит ожидающий поток
            conn = cls(s.hostname, s.port, timeout=timeout + 2)
            holder["conn"] = conn
            conn.request(method, path, body=data, headers=headers)   # bytes -> Content-Length, не chunked
            resp = conn.getresponse()
            result["r"] = (resp.status, resp.read(MAX_BODY + 1))
        except BaseException as e:   # noqa: BLE001 — передаём наверх как есть
            result["e"] = e
        finally:
            _abort(holder)
            done.set()

    threading.Thread(target=work, daemon=True, name="llm-request").start()
    deadline = time.monotonic() + timeout
    while not done.wait(0.1):
        if cancel is not None and cancel.is_set():
            _abort(holder)
            raise LLMError("отменено")
        if time.monotonic() > deadline:
            _abort(holder)
            raise LLMError(f"сервер не ответил за {int(timeout)} секунд")
    if cancel is not None and cancel.is_set():
        raise LLMError("отменено")
    err = result.get("e")
    if err is not None:
        if isinstance(err, TimeoutError):   # в 3.10+ socket.timeout — это он
            raise LLMError(f"сервер не ответил за {int(timeout)} секунд")
        if isinstance(err, (OSError, http.client.HTTPException)):
            raise LLMError("нет связи с сервером, проверьте интернет")
        raise err
    status, body = result["r"]
    if len(body) > MAX_BODY:
        raise LLMError("ответ сервера слишком большой")
    return status, body


def _headers(profile: dict, key: str, json_body: bool) -> dict:
    h = {"User-Agent": "GigaGolos", "Accept": "application/json"}
    if json_body:
        h["Content-Type"] = "application/json"
    user = {str(k): str(v) for k, v in (profile.get("headers") or {}).items()}
    lower = {k.lower() for k in user}
    if (key or "").strip() and "authorization" not in lower:
        h["Authorization"] = "Bearer " + key.strip()
    # свои заголовки перебивают наши, даже без учёта регистра
    for k in list(h):
        if k.lower() in lower:
            del h[k]
    h.update(user)
    for k, v in h.items():
        try:
            (k + v).encode("latin-1")   # http.client шлёт заголовки в latin-1
        except UnicodeEncodeError:
            raise LLMError("в ключе или заголовках есть недопустимые символы (не латиница)") from None
    return h


def _content(body: bytes) -> str:
    try:
        text = json.loads(body)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise LLMError("сервер ответил непонятно: в ответе нет текста") from None
    if not isinstance(text, str):
        raise LLMError("сервер ответил непонятно: в ответе нет текста")
    # модель, которая всё же думала вслух: оставляем только ответ
    i = text.find("</think>")
    if i >= 0:
        text = text[i + len("</think>"):]
    return text.strip()


# ── публичный API

def chat(text: str, prompt: str, profile: dict, key: str, *, extra: dict | None = None,
         timeout: float | None = None, cancel: threading.Event | None = None) -> str:
    global _send_reasoning_effort
    url = completions_url(profile.get("url", ""))
    host = urlsplit(url).hostname or ""
    if timeout is None:
        timeout = float(profile.get("timeout") or DEFAULT_TIMEOUT)
    # Gemini 3 не умеет отключать размышления и отвечает на «none» ошибкой 400
    with_reasoning = (bool(profile.get("reasoning_effort")) and _send_reasoning_effort
                      and not host.lower().endswith("googleapis.com"))
    headers = _headers(profile, key, True)

    def post(reasoning: bool) -> tuple[int, bytes]:
        body: dict = {"model": profile.get("model", ""),
                      "messages": [{"role": "system", "content": prompt},
                                   {"role": "user", "content": text}]}
        if reasoning:
            body["reasoning_effort"] = "none"
        body.update(profile.get("params") or {})
        body.update(extra or {})
        return _request("POST", url, headers, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                        timeout, cancel)

    status, data = post(with_reasoning)
    if with_reasoning and status in (400, 422):
        # Сервера отвечают по-разному, поэтому любой 400 — повод повторить без параметра.
        # Если и повтор упал, его ошибка и есть настоящая.
        status, data = post(False)
        if 200 <= status < 300:
            _send_reasoning_effort = False
    if not 200 <= status < 300:
        raise LLMError(describe_failure(status, data))
    return _content(data)


def list_models(profile: dict, key: str) -> list[str]:
    url = models_url(profile.get("url", ""))
    status, data = _request("GET", url, _headers(profile, key, False), None, 20.0, None)
    if not 200 <= status < 300:
        raise LLMError(describe_failure(status, data))
    try:
        ids = [m["id"] for m in json.loads(data)["data"] if isinstance(m.get("id"), str) and m["id"].strip()]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise LLMError("сервер ответил непонятно: нет списка моделей") from None
    return [i.removeprefix("models/") for i in ids if not _NON_CHAT.search(i)]


def probe(profile: dict, key: str) -> None:
    """Крошечный настоящий запрос: ключ, который видит модели, может не уметь чатиться (нет денег, нет доступа)."""
    chat("ок", "Ответь одним словом: ок", profile, key, timeout=20.0)


def _action_label(command: str | None) -> str:
    c = (command or "").lower()
    if "перевед" in c or "англ" in c:
        return "Перевожу…"
    if "сократ" in c or "короче" in c:
        return "Сокращаю…"
    if "сглад" in c or "мягче" in c or "вежлив" in c:
        return "Сглаживаю…"
    if "исправ" in c or "ошибк" in c:
        return "Исправляю…"
    return "Причёсываю…"


def transform(cfg: dict, body: str, command: str | None, selection: bool, status_cb) -> str:
    """Прогоняет текст через выбранный Мозг. command=None — «править каждую диктовку»."""
    from pisar import brain, config, local_brain   # лениво: brain пишется отдельно

    prompt = brain.build_prompt(cfg, command, selection)
    if cfg.get("dictionary", True) and hasattr(brain, "context_hints"):
        hints = brain.context_hints(body, config.load_context_dictionary())
        if hints:
            prompt += "\n\n" + hints
    message = brain.user_message(body, command, selection)
    action = _action_label(command)
    cancel = threading.Event()   # отмену снаружи пока не передаём: её нет в сигнатуре

    try:
        if cfg.get("brain") == "local":
            if not local_brain.downloaded():
                raise LLMError("модель Мозга не скачана")
            if not local_brain.running():
                status_cb("Запускаю нейронку…")
            local_brain.ensure_started(lambda sec: status_cb(f"Запускаю нейронку… {sec} с"), cancel)
            status_cb(action)
            profile = {"url": local_brain.endpoint(), "model": "local", "timeout": LOCAL_TIMEOUT,
                       "reasoning_effort": False}
            extra = {"temperature": 0.3, "max_tokens": 1024,
                     # Qwen3 может думать вслух в <think>, для правки текста это только медленно
                     "chat_template_kwargs": {"enable_thinking": False}}
            answer = chat(message, prompt, profile, local_brain.api_key(), extra=extra,
                          timeout=LOCAL_TIMEOUT, cancel=cancel)
            local_brain.touch()
        else:
            name = cfg.get("brain_profile", "")
            profile = (cfg.get("profiles") or {}).get(name)
            if not profile:
                raise LLMError("не выбран сервер нейросети: откройте настройки Мозга")
            if not str(profile.get("model", "")).strip():
                raise LLMError("у сервера не указана модель")
            status_cb(action)
            # без max_tokens: новые модели OpenAI его не принимают; от длинных ответов защищает check_length
            answer = chat(message, prompt, profile, config.get_key(name))
        answer = brain.unwrap_answer(answer, body)
        brain.check_length(answer, body)
    except local_brain.LocalBrainError as e:
        raise LLMError(str(e)) from e
    except brain.BrainError as e:
        raise LLMError(str(e)) from e
    if command is None and brain.looks_like_refusal(answer, body):
        raise LLMError("нейросеть ответила не по делу")
    return answer
