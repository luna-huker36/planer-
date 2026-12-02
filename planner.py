import argparse
import getpass
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quick_tunnel import quick_tunnel
from storage import Store
from telegram_bot import PlannerBot, Telegram, TelegramError, identify_owner

ROOT = Path(__file__).resolve().parent
PAIRING_FILE = ROOT / "data" / "telegram.env"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
LOG = logging.getLogger(__name__)


def load_env(path=ROOT / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            os.environ.setdefault(name, value.strip())


class Settings:
    def __init__(self):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.host = os.getenv("PLANNER_HOST", "127.0.0.1")
        self.port = int(os.getenv("PLANNER_PORT", "8080"))
        self.path = os.getenv("PLANNER_DB", str(ROOT / "data" / "planner.sqlite3"))
        self.timezone = ZoneInfo(os.getenv("PLANNER_TIMEZONE", "Europe/Moscow"))
        self.owner = int(os.getenv("TELEGRAM_OWNER_ID") or 0)
        self.url = os.getenv("TELEGRAM_WEBAPP_URL", "")

        if not 1 <= self.port <= 65535:
            raise ValueError("Укажи порт от 1 до 65535 в PLANNER_PORT.")
        if self.token:
            parts = urlsplit(self.url)
            if not 0 < self.owner < 2**52:
                raise ValueError("Укажи TELEGRAM_OWNER_ID. Его можно узнать через --identify.")
            if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                    or parts.path not in ("", "/") or parts.query or parts.fragment):
                raise ValueError("Укажи корневой HTTPS-адрес в TELEGRAM_WEBAPP_URL.")
        elif self.host != "127.0.0.1":
            raise ValueError("Локальный режим доступен на 127.0.0.1. Для сервера настрой Telegram.")


def telegram_user(raw, token, now=None):
    try:
        pairs = parse_qsl(raw, strict_parsing=True, max_num_fields=32, errors="strict", keep_blank_values=True)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        supplied = fields.pop("hash")
        if not re.fullmatch(r"[0-9a-f]{64}", supplied):
            return None
        check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        key = hmac.digest(b"WebAppData", token.encode(), hashlib.sha256)
        expected = hmac.digest(key, check.encode(), hashlib.sha256).hex()
        if not hmac.compare_digest(supplied, expected):
            return None
        timestamp = int(fields["auth_date"])
        age = (time.time() if now is None else now) - timestamp
        if not -60 <= age <= 24 * 60 * 60:
            return None
        user = json.loads(fields["user"])
        if type(user.get("id")) is int:
            return user["id"]
    except (KeyError, ValueError, UnicodeError, AttributeError):
        pass
    return None


class PlannerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        route = urlsplit(self.path).path
        if route in ASSETS:
            filename, content_type = ASSETS[route]
            content = (ROOT / "web" / filename).read_bytes()
            if route == "/" and not self.server.settings.token:
                content = content.replace(b'  <script src="https://telegram.org/js/telegram-web-app.js" defer></script>\n', b"")
            self.respond(200, content, content_type)
        elif route == "/health":
            self.json_response(200, {"status": "ok"})
        else:
            self.api(route)

    def do_POST(self):
        self.api(urlsplit(self.path).path)

    def do_PATCH(self):
        self.api(urlsplit(self.path).path)

    def do_DELETE(self):
        self.api(urlsplit(self.path).path)

    def api(self, route):
        task_route = re.fullmatch(r"/api/tasks/([0-9]{1,18})(/done)?", route)
        if route != "/api/tasks" and not task_route:
            self.json_response(404, {"error": "Страница не найдена."})
            return
        settings, store = self.server.settings, self.server.store
        if settings.token:
            kind, _, raw = self.headers.get("Authorization", "").partition(" ")
            authorized = kind == "TMA" and telegram_user(raw, settings.token) == settings.owner
        else:
            allowed_hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}
            host = self.headers.get("Host")
            origin = self.headers.get("Origin")
            authorized = host in allowed_hosts and (not origin or origin == f"http://{host}")
        if not authorized:
            self.json_response(401, {"error": "Открой планер кнопкой в личном чате с ботом."})
            return
        try:
            if route == "/api/tasks" and self.command == "GET":
                self.json_response(200, {
                    "tasks": store.list(), "today": datetime.now(settings.timezone).date().isoformat(),
                    "timezone": settings.timezone.key,
                })
                return
            if route == "/api/tasks" and self.command == "POST":
                self.json_response(201, store.create(self.body()))
                return
            if task_route:
                task_id = int(task_route[1])
                if self.command == "PATCH":
                    data = self.body()
                    result = store.set_done(task_id, data.get("done")) if task_route[2] else store.edit(task_id, data)
                    self.task_response(result)
                    return
                if self.command == "DELETE" and not task_route[2]:
                    self.task_response({"id": task_id} if store.delete(task_id) else None)
                    return
            self.json_response(405, {"error": "Действие недоступно."})
        except ValueError as exc:
            self.json_response(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            LOG.error("Ошибка HTTP API: %s", type(exc).__name__)
            self.json_response(500, {"error": "Не удалось сохранить изменения. Попробуй ещё раз."})

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Не удалось прочитать данные задачи.")
        size_text = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,5}", size_text) or not 0 < int(size_text) <= 16384:
            raise ValueError("Некорректный размер запроса.")
        try:
            data = json.loads(self.rfile.read(int(size_text)))
        except (ValueError, UnicodeError):
            raise ValueError("Не удалось прочитать данные задачи.") from None
        if not isinstance(data, dict):
            raise ValueError("Не удалось прочитать данные задачи.")
        return data

    def task_response(self, task):
        if task:
            self.json_response(200, task)
        else:
            self.json_response(404, {"error": "Задача уже удалена."})

    def json_response(self, status, payload):
        self.respond(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def respond(self, status, payload, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' https://telegram.org; "
                         "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(payload)


def check_token_format(token):
    if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", token):
        raise ValueError("Проверь формат токена от BotFather.")


def check_webhook(api):
    if api.call("getWebhookInfo").get("url"):
        raise ValueError("У этого бота уже включён webhook. Используй отдельного бота для планера.")


def remember_pairing(token, owner):
    PAIRING_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(PAIRING_FILE, "x", encoding="utf-8",
                  opener=lambda path, flags: os.open(path, flags, 0o600)) as pairing:
            pairing.write(f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_OWNER_ID={owner}\n")
    except FileExistsError:
        pass


def pair_bot():
    # An explicit token from the environment or .env takes precedence over a previous pairing.
    if not os.getenv("TELEGRAM_BOT_TOKEN"):
        for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID"):
            if os.environ.get(name) == "":
                os.environ.pop(name)
        load_env(PAIRING_FILE)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not token:
        if not sys.stdin.isatty():
            raise ValueError("Открой Терминал на Mac, чтобы ввести токен от BotFather.")
        token = getpass.getpass("Вставь токен от BotFather и нажми Enter (ввод скрыт): ").strip()
    check_token_format(token)
    api = Telegram(token)
    username = api.call("getMe")["username"]
    check_webhook(api)
    owner = int(os.getenv("TELEGRAM_OWNER_ID") or 0)
    if not owner:
        owner = identify_owner(api, username)
    if not 0 < owner < 2**52:
        raise ValueError("Проверь TELEGRAM_OWNER_ID в настройках.")
    remember_pairing(token, owner)
    os.environ["TELEGRAM_BOT_TOKEN"] = token
    os.environ["TELEGRAM_OWNER_ID"] = str(owner)
    return api, username


def run_server(server, settings, api=None, username=None):
    server.settings, server.store = settings, Store(settings.path)
    stop = Event()
    if api:
        bot = PlannerBot(api, server.store, settings)
        Thread(target=bot.run, args=(stop,), daemon=True).start()
    if username:
        print(f"Открой https://t.me/{username} и нажми «Открыть планер» или отправь /start.", flush=True)
    else:
        print(f"Планер запущен · http://{settings.host}:{settings.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()


def serve(settings, api=None, username=None):
    with ThreadingHTTPServer((settings.host, settings.port), PlannerHandler) as server:
        run_server(server, settings, api, username)


def start_telegram():
    url = os.getenv("TELEGRAM_WEBAPP_URL", "")
    host = os.getenv("PLANNER_HOST", "127.0.0.1")
    if not url and host != "127.0.0.1":
        raise ValueError("Для пробного запуска укажи PLANNER_HOST=127.0.0.1.")
    api, username = pair_bot()
    if url:
        serve(Settings(), api, username)
        return

    # Hold a dedicated local port before publishing any route to it.
    with ThreadingHTTPServer((host, 0), PlannerHandler) as server:
        print("Получаем временный HTTPS-адрес для Telegram…", flush=True)
        with quick_tunnel(server.server_port) as public_url:
            os.environ["TELEGRAM_WEBAPP_URL"] = public_url
            os.environ["PLANNER_PORT"] = str(server.server_port)
            run_server(server, Settings(), api, username)


def main():
    parser = argparse.ArgumentParser(description="Личный планер apple app")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--identify", action="store_true", help="Узнать свой ID через личный чат с ботом")
    mode.add_argument("--telegram", action="store_true", help="Подключить бота и запустить Telegram Mini App")
    args = parser.parse_args()
    load_env()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        if args.identify:
            if not token:
                raise ValueError("Сначала укажи TELEGRAM_BOT_TOKEN в .env.")
            check_token_format(token)
            identify_owner(Telegram(token))
            return
        if args.telegram:
            start_telegram()
            return
        settings = Settings()
        if settings.token:
            check_token_format(settings.token)
            api = Telegram(settings.token)
            check_webhook(api)
            serve(settings, api)
        else:
            serve(settings)
    except (KeyboardInterrupt, EOFError):
        pass
    except (ValueError, OSError, ZoneInfoNotFoundError, TelegramError) as exc:
        parser.exit(1, f"Запуск прерван. {exc}\n")


if __name__ == "__main__":
    main()
