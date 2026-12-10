"""Модуль для работы с базой данных SQLite приложения WorkoutИИ."""

import os
import sqlite3
import sys

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.path.join(BASE_DIR, "workoutAI.db")

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.execute("PRAGMA foreign_keys = ON")
conn.row_factory = sqlite3.Row
cursor = conn.cursor()


cursor.execute(
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        is_current INTEGER NOT NULL DEFAULT 0 CHECK(is_current IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
"""
)

cursor.execute(
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_one_current
    ON users(is_current) WHERE is_current = 1
"""
)


cursor.execute(
    """
    CREATE TABLE IF NOT EXISTS workouts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        day_of_week INTEGER NOT NULL CHECK(day_of_week BETWEEN 0 AND 6),
        order_in_day INTEGER NOT NULL,
        kind TEXT NOT NULL,
        status TEXT DEFAULT 'planned' CHECK(status IN ('planned', 'done')),
        UNIQUE(user_id, day_of_week, order_in_day),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )
"""
)

cursor.execute(
    "CREATE INDEX IF NOT EXISTS idx_workouts_user ON workouts(user_id)"
)
cursor.execute(
    "CREATE INDEX IF NOT EXISTS idx_workouts_user_day "
    "ON workouts(user_id, day_of_week)"
)

cursor.execute(
    """
    CREATE TABLE IF NOT EXISTS exercises (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workout_id INTEGER NOT NULL,
        name TEXT NOT NULL CHECK(length(trim(name)) > 0),
        sets INTEGER NOT NULL CHECK(sets > 0),
        reps INTEGER NOT NULL CHECK(reps > 0),
        weight REAL DEFAULT 0 CHECK(weight >= 0),
        order_num INTEGER NOT NULL,
        FOREIGN KEY (workout_id) REFERENCES workouts(id) ON DELETE CASCADE
    )
"""
)
cursor.execute(
    "CREATE INDEX IF NOT EXISTS idx_exercises_workout "
    "ON exercises(workout_id)"
)
conn.commit()


class WorkoutLimitError(Exception):
    """Исключение при попытке добавить больше 2 тренировок в один день."""
    pass


# --- Внутренние помощники -------------------------------------------------
def _get_current_user_id():
    """Возвращает id активного пользователя или None, если никто не вошёл."""
    cursor.execute("SELECT id FROM users WHERE is_current = 1 LIMIT 1")
    row = cursor.fetchone()
    return row["id"] if row else None


# --- Пользователи ---------------------------------------------------------
def add_user(username):
    """
    Вход/регистрация пользователя по имени.

    Если аккаунт с таким именем уже есть — делает его активным.
    Если нет — создаёт новый и сразу делает активным.
    Возвращает id пользователя.
    """
    username = username.strip()
    if not username:
        raise ValueError("Имя пользователя не может быть пустым")

    cursor.execute("SELECT id FROM users WHERE name = ?", (username,))
    row = cursor.fetchone()

    # Снимаем флаг "текущего" со всех — новый станет единственным.
    cursor.execute("UPDATE users SET is_current = 0")

    if row:
        user_id = row["id"]
        cursor.execute(
            "UPDATE users SET is_current = 1 WHERE id = ?", (user_id,)
        )
    else:
        cursor.execute(
            "INSERT INTO users (name, is_current) VALUES (?, 1)",
            (username,),
        )
        user_id = cursor.lastrowid

    conn.commit()
    return user_id


def get_user():
    """Возвращает имя активного пользователя или None, если никто не вошёл."""
    cursor.execute("SELECT name FROM users WHERE is_current = 1 LIMIT 1")
    row = cursor.fetchone()
    return row["name"] if row else None


def get_users():
    """Возвращает список всех аккаунтов: [{'id', 'name', 'is_current'}, ...]."""
    cursor.execute("SELECT id, name, is_current FROM users ORDER BY id")
    return [dict(r) for r in cursor.fetchall()]


def set_current_user(user_id):
    """Делает указанного пользователя активным (для будущего экрана переключения)."""
    cursor.execute("UPDATE users SET is_current = 0")
    cursor.execute(
        "UPDATE users SET is_current = 1 WHERE id = ?", (user_id,)
    )
    conn.commit()


# --- Тренировки -----------------------------------------------------------
def get_week():
    """Количество тренировок по дням недели у текущего пользователя."""
    user_id = _get_current_user_id()
    counts = [0] * 7
    if user_id is None:
        return counts

    cursor.execute(
        "SELECT day_of_week, COUNT(*) AS count FROM workouts "
        "WHERE user_id = ? GROUP BY day_of_week",
        (user_id,),
    )
    for row in cursor.fetchall():
        counts[row["day_of_week"]] = row["count"]
    return counts


def get_day(day_of_week):
    """
    Тренировки выбранного дня текущего пользователя:
    [{'id', 'order_in_day', 'kind', 'status',
      'exercises': [{'name','sets','reps','weight','order_num'}, ...]}, ...]
    """
    user_id = _get_current_user_id()
    if user_id is None:
        return []

    cursor.execute(
        "SELECT id, order_in_day, kind, status FROM workouts "
        "WHERE day_of_week = ? AND user_id = ? ORDER BY order_in_day",
        (day_of_week, user_id),
    )
    workouts = cursor.fetchall()

    data = []
    for w in workouts:
        cursor.execute(
            "SELECT name, sets, reps, weight, order_num FROM exercises "
            "WHERE workout_id = ? ORDER BY order_num",
            (w["id"],),
        )
        workout = dict(w)
        workout["exercises"] = [dict(ex) for ex in cursor.fetchall()]
        data.append(workout)
    return data


def save_workout(workout_id, day_of_week, kind, status, exercises):
    """
    Атомарно сохраняет/обновляет тренировку вместе со списком упражнений.
    При ошибке откатывает транзакцию.
    """
    user_id = _get_current_user_id()
    if user_id is None:
        raise RuntimeError("Нет активного пользователя")

    try:
        if workout_id:
            # UPDATE ограничен текущим юзером — чужую тренировку не тронуть.
            cursor.execute(
                "UPDATE workouts SET kind = ?, status = ? "
                "WHERE id = ? AND user_id = ?",
                (kind, status, workout_id, user_id),
            )
            cursor.execute(
                "DELETE FROM exercises WHERE workout_id = ?", (workout_id,)
            )
        else:
            cursor.execute(
                "SELECT COUNT(*) AS count FROM workouts "
                "WHERE day_of_week = ? AND user_id = ?",
                (day_of_week, user_id),
            )
            if cursor.fetchone()["count"] >= 2:
                raise WorkoutLimitError("Больше 2 тренировок в день нельзя")

            cursor.execute(
                "INSERT INTO workouts "
                "(user_id, day_of_week, order_in_day, kind, status) "
                "VALUES (?, ?, "
                "(SELECT COALESCE(MAX(order_in_day), 0) + 1 FROM workouts "
                " WHERE day_of_week = ? AND user_id = ?), ?, ?)",
                (user_id, day_of_week, day_of_week, user_id, kind, status),
            )
            workout_id = cursor.lastrowid

        for i, ex in enumerate(exercises):
            cursor.execute(
                "INSERT INTO exercises "
                "(workout_id, name, sets, reps, weight, order_num) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    workout_id,
                    ex["name"],
                    ex["sets"],
                    ex["reps"],
                    ex["weight"],
                    i,
                ),
            )

        conn.commit()
        return workout_id
    except Exception:
        conn.rollback()
        raise


def clean_week():
    """Очищает расписание текущего пользователя (других юзеров не трогает)."""
    user_id = _get_current_user_id()
    if user_id is None:
        return
    cursor.execute("DELETE FROM workouts WHERE user_id = ?", (user_id,))
    conn.commit()


def delete_workout(workout_id):
    """Удаляет тренировку по ID (только свою, упражнения — каскадом)."""
    user_id = _get_current_user_id()
    if user_id is None:
        return
    cursor.execute(
        "DELETE FROM workouts WHERE id = ? AND user_id = ?",
        (workout_id, user_id),
    )
    conn.commit()