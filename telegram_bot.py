import json
import logging
import os
import re
import secrets
import socket
import ssl
import sys
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from storage import DATE, DAY_MINUTES, TIME

LOG = logging.getLogger(__name__)
HELP = (
    "apple app · твой планер\n\n"
    "Отправь обычное сообщение, чтобы добавить задачу во входящие.\n\n"
    "/add 09:30 Позвонить — задача на сегодня\n"
    "/add 18:00 45м Тренировка — с длительностью\n"
    "/add 2026-12-01 18:00 Тренировка — на выбранную дату\n"
    "/today — план на сегодня\n"
    "/tomorrow — план на завтра\n"
    "/inbox — входящие\n"
    "/done 7 — завершить задачу по номеру"
)
COMMANDS = {
    "start": "Открыть планер и подсказку",
    "add": "Добавить задачу",
    "today": "План на сегодня",
    "tomorrow": "План на завтра",
    "inbox": "Входящие задачи",
    "done": "Завершить задачу по номеру",
    "help": "Подсказка по командам",
}


class TelegramError(RuntimeError):
    def __init__(self, method, code=None, detail=None):
        self.code = code
        if method == "getMe" and code in (401, 404):
            detail = f"Telegram отклонил токен бота (HTTP {code}). Проверь токен в BotFather."
        super().__init__(f"Telegram {method}: " + (detail or (f"код {code}" if code else "ошибка соединения")))


def telegram_tls_context():
    if sys.platform == "darwin":
        paths = ssl.get_default_verify_paths()
        mac_ca_file = Path("/etc/ssl/cert.pem")
        if (
            not (paths.cafile or paths.capath)
            and not (os.getenv(paths.openssl_cafile_env) or os.getenv(paths.openssl_capath_env))
            and mac_ca_file.is_file()
        ):
            return ssl.create_default_context(cafile=mac_ca_file)
    return ssl.create_default_context()


def connection_detail(error):
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "не удалось проверить HTTPS-сертификат api.telegram.org."
    if isinstance(cause, socket.gaierror):
        return "не удалось найти api.telegram.org через DNS."
    if isinstance(cause, TimeoutError):
        return "api.telegram.org не ответил вовремя."
    if isinstance(cause, ssl.SSLError):
        return "не удалось установить защищённое соединение с api.telegram.org."
    if isinstance(cause, ValueError):
        return "не удалось прочитать ответ api.telegram.org."
    return "не удалось соединиться с api.telegram.org."


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.tls = telegram_tls_context()

    def call(self, method, **data):
        request = Request(
            self.base + method, json.dumps(data).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=40, context=self.tls) as response:
                payload = json.load(response)
        except HTTPError as exc:
            raise TelegramError(method, exc.code) from None
        except (OSError, ValueError) as exc:
            raise TelegramError(method, detail=connection_detail(exc)) from None
        if not payload.get("ok"):
            raise TelegramError(method, payload.get("error_code"))
        return payload["result"]

    def updates(self, offset, allowed_updates):
        return self.call("getUpdates", offset=offset, timeout=25, allowed_updates=allowed_updates)


def private_sender(message):
    sender = message.get("from", {})
    chat = message.get("chat", {})
    if chat.get("type") == "private" and chat.get("id") == sender.get("id") and not sender.get("is_bot"):
        return sender.get("id")
    return None


def identify_owner(api, username=None):
    if username is None:
        username = api.call("getMe")["username"]
    code = secrets.token_urlsafe(9)
    print(f"Отправь боту https://t.me/{username} сообщение /start {code}", flush=True)
    offset = 0
    while True:
        updates = api.updates(offset, ["message"])
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message", {})
            sender = private_sender(message)
            if sender and message.get("text") == f"/start {code}":
                print(f"TELEGRAM_OWNER_ID={sender}", flush=True)
                return sender


def parse_add(text, today):
    day = hour = ""
    duration = None
    title = text.strip()
    first, _, remainder = title.partition(" ")
    if DATE.fullmatch(first):
        day, title = first, remainder.lstrip()
        first, _, remainder = title.partition(" ")
    if TIME.fullmatch(first):
        day, hour, title = day or today, first, remainder.lstrip()
        first, _, remainder = title.partition(" ")
        if match := re.fullmatch(r"([0-9]{1,4})[мm]", first, re.IGNORECASE):
            duration, title = int(match[1]), remainder.lstrip()
    return {"title": title, "day": day, "time": hour, "duration": duration}


def schedule_time(task):
    start = task["time"]
    if not start or task["duration"] is None:
        return start
    hours, minutes = map(int, start.split(":"))
    end = hours * 60 + minutes + task["duration"]
    end_hours, end_minutes = divmod(end % DAY_MINUTES, 60)
    suffix = " (+1 день)" if end >= DAY_MINUTES else ""
    return f"{start}–{end_hours:02d}:{end_minutes:02d}{suffix}"


class PlannerBot:
    def __init__(self, api, store, settings):
        self.api = api
        self.store = store
        self.owner = settings.owner
        self.tz = settings.timezone
        self.webapp = {"text": "Открыть планер", "web_app": {"url": settings.url}}

    def send(self, text, rows=()):
        self.api.call(
            "sendMessage", chat_id=self.owner, text=text,
            reply_markup={"inline_keyboard": [*rows, [self.webapp]]},
        )

    def menu(self):
        try:
            self.api.call("setChatMenuButton", chat_id=self.owner, menu_button={"type": "web_app", **self.webapp})
        except TelegramError as exc:
            LOG.warning("%s. Кнопка также доступна в ответе на /start.", exc)
        else:
            LOG.info("Кнопка «Открыть планер» подключена в личном чате.")
        try:
            self.api.call("setMyCommands",
                          scope={"type": "chat", "chat_id": self.owner},
                          commands=[{"command": name, "description": desc} for name, desc in COMMANDS.items()])
        except TelegramError as exc:
            LOG.warning("%s", exc)

    def run(self, stop: Event):
        self.menu()
        offset = 0
        while not stop.is_set():
            try:
                updates = self.api.updates(offset, ["message", "callback_query"])
            except TelegramError as exc:
                LOG.warning("%s. Для режима опроса нужен бот без активного webhook и один экземпляр сервера.", exc)
                stop.wait(5)
                continue
            for update in updates:
                try:
                    self.handle(update)
                except Exception as exc:
                    LOG.warning("Не удалось обработать обновление: %s", type(exc).__name__)
                offset = update["update_id"] + 1

    def handle(self, update):
        if query := update.get("callback_query"):
            sender = query.get("from", {}).get("id")
            chat = query.get("message", {}).get("chat", {})
            callback = re.fullmatch(r"done:([0-9]{1,18})", query.get("data", ""))
            if sender == self.owner and chat.get("id") == self.owner and chat.get("type") == "private" and callback:
                task = self.store.set_done(int(callback[1]), True)
                self.api.call("answerCallbackQuery", callback_query_id=query["id"],
                              text="Отмечено выполненным" if task else "Задача уже удалена")
            return

        message = update.get("message", {})
        text = message.get("text", "").strip()
        if private_sender(message) != self.owner or not text:
            return
        today = datetime.now(self.tz).date()
        head, _, argument = text.partition(" ")
        command = head.split("@", 1)[0].lower()
        if command in ("/start", "/help"):
            self.menu()
            self.send(HELP)
        elif command == "/today":
            self.show("Сегодня", today.isoformat())
        elif command == "/tomorrow":
            self.show("Завтра", (today + timedelta(days=1)).isoformat())
        elif command == "/inbox":
            self.show("Входящие", "")
        elif command == "/done":
            if not re.fullmatch(r"[0-9]{1,18}", argument.strip()):
                self.send("Укажи номер задачи, например /done 7.")
                return
            task = self.store.set_done(int(argument), True)
            self.send(f"✓ {task['title']}" if task else "Такой задачи уже нет.")
        elif command == "/add" or not text.startswith("/"):
            fields = parse_add(argument, today.isoformat()) if command == "/add" else {"title": text}
            try:
                task = self.store.create(fields, telegram_message=message["message_id"])
            except ValueError as exc:
                self.send(str(exc))
                return
            location = "во входящих"
            if task["day"]:
                when = schedule_time(task)
                location = "в плане на " + task["day"] + (f" в {when}" if when else "")
            self.send(f"Добавлено {location}\n#{task['id']} {task['title']}")
        else:
            self.send("Список команд доступен по /help.")

    def show(self, heading, day):
        tasks = [task for task in self.store.list() if task["day"] == day and not task["done"]]
        if not tasks:
            self.send(f"{heading}\n\nАктивных задач пока нет.")
            return
        lines = [heading, ""]
        rows = []
        for task in tasks[:12]:
            when = schedule_time(task)
            high = "!" if task["priority"] == "high" else "•"
            lines.append(f"{high} " + (f"{when} · " if when else "") + f"{task['title']} · #{task['id']}")
            rows.append([{"text": f"✓ #{task['id']} {task['title'][:40]}", "callback_data": f"done:{task['id']}"}])
        if len(tasks) > 12:
            lines.append(f"\nЕщё {len(tasks) - 12} в планере.")
        self.send("\n".join(lines), rows)
