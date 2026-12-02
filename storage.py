import re
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
DAY_MINUTES = 24 * 60
TASK_COLUMNS = "id, title, notes, day, time, duration, priority, done"


def task_fields(data):
    if not isinstance(data, dict):
        raise ValueError("Не удалось прочитать задачу.")
    title = data.get("title")
    notes = data.get("notes", "")
    day = data.get("day", "")
    hour = data.get("time", "")
    duration = data.get("duration")
    priority = data.get("priority", "normal")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
        raise ValueError("В названии должно быть от 1 до 160 символов.")
    if not isinstance(notes, str) or len(notes.strip()) > 1000:
        raise ValueError("В заметке может быть до 1000 символов.")
    if not isinstance(day, str) or not isinstance(hour, str):
        raise ValueError("Укажи корректные дату и время.")
    if day:
        try:
            if not DATE.fullmatch(day) or not 1900 <= date.fromisoformat(day).year <= 9998:
                raise ValueError()
        except ValueError:
            raise ValueError("Укажи дату в формате ГГГГ-ММ-ДД.") from None
    if hour and (not day or not TIME.fullmatch(hour)):
        raise ValueError("Укажи дату и время в формате ЧЧ:ММ.")
    if duration is not None and (type(duration) is not int or not 1 <= duration <= DAY_MINUTES or not hour):
        raise ValueError("Укажи время начала и длительность от 1 до 1440 минут.")
    if priority not in ("normal", "high"):
        raise ValueError("Выбери приоритет задачи.")
    return {"title": title.strip(), "notes": notes.strip(), "day": day, "time": hour,
            "duration": duration, "priority": priority}


def as_task(row):
    if row is None:
        return None
    return {**dict(row), "done": bool(row["done"])}


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    day TEXT NOT NULL,
                    time TEXT NOT NULL,
                    duration INTEGER CHECK (duration BETWEEN 1 AND 1440),
                    priority TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    telegram_message INTEGER UNIQUE
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            if "duration" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN duration INTEGER CHECK (duration BETWEEN 1 AND 1440)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def list(self):
        with self.connection() as db:
            return [as_task(row) for row in db.execute(
                f"SELECT {TASK_COLUMNS} FROM tasks "
                "ORDER BY day, time = '', time, id"
            )]

    def create(self, data, telegram_message=None):
        fields = task_fields(data)
        with self.connection() as db:
            row = db.execute(
                "INSERT INTO tasks (title, notes, day, time, duration, priority, telegram_message) "
                "VALUES (:title, :notes, :day, :time, :duration, :priority, :telegram_message) "
                "ON CONFLICT (telegram_message) DO NOTHING "
                f"RETURNING {TASK_COLUMNS}",
                {**fields, "telegram_message": telegram_message},
            ).fetchone()
            if row is None:
                row = db.execute(
                    f"SELECT {TASK_COLUMNS} FROM tasks WHERE telegram_message = ?",
                    (telegram_message,),
                ).fetchone()
        return as_task(row)

    def edit(self, task_id, data):
        fields = task_fields(data)
        with self.connection() as db:
            return as_task(db.execute(
                "UPDATE tasks SET title = :title, notes = :notes, day = :day, "
                "time = :time, priority = :priority, duration = CASE "
                "WHEN :time = '' THEN NULL WHEN :keep_duration THEN duration ELSE :duration END "
                f"WHERE id = :id RETURNING {TASK_COLUMNS}",
                {**fields, "id": task_id, "keep_duration": "duration" not in data},
            ).fetchone())

    def set_done(self, task_id, done):
        if type(done) is not bool:
            raise ValueError("Укажи статус задачи.")
        with self.connection() as db:
            return as_task(db.execute(
                "UPDATE tasks SET done = ? WHERE id = ? "
                f"RETURNING {TASK_COLUMNS}",
                (done, task_id),
            ).fetchone())

    def delete(self, task_id):
        with self.connection() as db:
            return bool(db.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount)
