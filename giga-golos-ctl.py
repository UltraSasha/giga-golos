#!/usr/bin/python3
"""Команды запущенной диктовке из командной строки и из сочетаний клавиш GNOME.

    giga-golos-ctl toggle [--send] [--source gnome-key]   начать или закончить запись
    giga-golos-ctl status

На GNOME без портала (42–47) по нажатию своего сочетания GNOME запускает
`giga-golos-ctl toggle --source gnome-key`. Диктовка не запущена — запускаем
её и ждём сокета. Только стандартная библиотека: запуск должен быть быстрым.
"""
import json
import os
import socket
import subprocess
import sys
import time

# Те же значения, что в pisar/identity.py: скрипт запускается с -I и pisar не импортирует.
APP_ID = "io.github.ultrasasha.GigaGolos"
SLUG = "giga-golos"


def sock_path() -> str:
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(run, f"{SLUG}.sock")


def ask(req: dict, timeout: float = 2.0):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock_path())
            s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data.decode()) if data.strip() else {}
    except (OSError, ValueError):
        return None


def start_daemon() -> None:
    """Через пункт меню: тогда портал и GNOME узнают приложение по app id."""
    for cmd in (["gtk-launch", APP_ID], ["/usr/bin/giga-golos-daemon"],
                ["/usr/local/bin/giga-golos-daemon"]):
        try:
            subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    cmd = argv[0]
    if cmd == "status":
        reply = ask({"cmd": "status"})
        print(json.dumps(reply, ensure_ascii=False, indent=2) if reply is not None
              else "диктовка не запущена")
        return 0 if reply is not None else 1
    if cmd == "toggle":
        source = argv[argv.index("--source") + 1] if "--source" in argv[:-1] else "cli"
        req = {"cmd": "toggle", "send": "--send" in argv, "source": source}
        reply = ask(req)
        if reply is None:
            start_daemon()
            deadline = time.monotonic() + 15
            while reply is None and time.monotonic() < deadline:
                time.sleep(0.3)
                reply = ask(req)
        if reply is None:
            print("диктовка не запустилась", file=sys.stderr)
            return 1
        if not reply.get("ok", True):
            print(reply.get("error", "не получилось"), file=sys.stderr)
            return 1
        return 0
    print(f"не знаю команды {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
