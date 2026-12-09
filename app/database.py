import aiosqlite
from app.config import settings

async def init_db():
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                coin TEXT NOT NULL,
                pct REAL NOT NULL,
                mins INTEGER NOT NULL,
                last_alert REAL DEFAULT 0
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_alerts_chat_id ON alerts(chat_id)"
        )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS price_history (
                coin TEXT NOT NULL,
                ts REAL NOT NULL,
                price REAL NOT NULL,
                source TEXT NOT NULL
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_price_history_ts ON price_history(ts)"
        )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS spread_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                coin TEXT NOT NULL,
                min_pct REAL NOT NULL,
                volume REAL NOT NULL,
                last_alert REAL DEFAULT 0
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_spread_alerts_chat_id ON spread_alerts(chat_id)"
        )
        await db.commit()

MAX_ALERTS_PER_USER = 20

async def add_alert(chat_id: int, coin: str, pct: float, mins: int) -> bool:
    """Добавляет правило. Возвращает False, если у пользователя уже MAX_ALERTS_PER_USER правил.

    Проверка лимита и вставка — один SQL-запрос, поэтому параллельные запросы
    не могут превысить лимит.
    """
    async with aiosqlite.connect(settings.DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO alerts (chat_id, coin, pct, mins)
            SELECT ?, ?, ?, ?
            WHERE (SELECT COUNT(*) FROM alerts WHERE chat_id = ?) < ?
            """,
            (chat_id, coin.upper(), abs(pct), mins, chat_id, MAX_ALERTS_PER_USER)
        )
        await db.commit()
        return cursor.rowcount == 1

async def get_user_alerts(chat_id: int) -> list:
    async with aiosqlite.connect(settings.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, coin, pct, mins FROM alerts WHERE chat_id = ?", (chat_id,)
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

async def delete_alert(alert_id: int, chat_id: int):
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute(
            "DELETE FROM alerts WHERE id = ? AND chat_id = ?", (alert_id, chat_id)
        )
        await db.commit()

async def delete_user_alerts(chat_id: int) -> int:
    """Удаляет все правила пользователя; возвращает число удалённых."""
    async with aiosqlite.connect(settings.DB_PATH) as db:
        cursor = await db.execute("DELETE FROM alerts WHERE chat_id = ?", (chat_id,))
        await db.commit()
        return cursor.rowcount

async def get_all_alerts() -> list:
    async with aiosqlite.connect(settings.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM alerts")
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

async def update_last_alert(alert_id: int, timestamp: float):
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute(
            "UPDATE alerts SET last_alert = ? WHERE id = ?", (timestamp, alert_id)
        )
        await db.commit()

async def save_price_points(points: list[tuple[str, float, float, str]], min_ts: float) -> None:
    """Сохраняет срез цен и удаляет точки старше min_ts."""
    if not points:
        return
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.executemany(
            "INSERT INTO price_history (coin, ts, price, source) VALUES (?, ?, ?, ?)",
            points,
        )
        await db.execute("DELETE FROM price_history WHERE ts < ?", (min_ts,))
        await db.commit()

async def load_price_points(min_ts: float) -> list[tuple[str, float, float, str]]:
    """Загружает сохранённые точки истории не старше min_ts в хронологическом порядке."""
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        cursor = await db.execute(
            "SELECT coin, ts, price, source FROM price_history WHERE ts >= ? ORDER BY ts ASC",
            (min_ts,),
        )
        rows = await cursor.fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

async def add_spread_alert(chat_id: int, coin: str, min_pct: float, volume: float) -> bool:
    """Добавляет правило алерта на спред с атомарной проверкой лимита."""
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        cursor = await db.execute(
            """
            INSERT INTO spread_alerts (chat_id, coin, min_pct, volume)
            SELECT ?, ?, ?, ?
            WHERE (SELECT COUNT(*) FROM spread_alerts WHERE chat_id = ?) < ?
            """,
            (chat_id, coin.upper(), abs(min_pct), volume, chat_id, MAX_ALERTS_PER_USER),
        )
        await db.commit()
        return cursor.rowcount == 1

async def get_user_spread_alerts(chat_id: int) -> list:
    async with aiosqlite.connect(settings.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT id, coin, min_pct, volume FROM spread_alerts WHERE chat_id = ?",
            (chat_id,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

async def delete_spread_alert(alert_id: int, chat_id: int):
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute(
            "DELETE FROM spread_alerts WHERE id = ? AND chat_id = ?",
            (alert_id, chat_id),
        )
        await db.commit()

async def delete_user_spread_alerts(chat_id: int) -> int:
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        cursor = await db.execute("DELETE FROM spread_alerts WHERE chat_id = ?", (chat_id,))
        await db.commit()
        return cursor.rowcount

async def get_all_spread_alerts() -> list:
    async with aiosqlite.connect(settings.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM spread_alerts")
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

async def update_last_spread_alert(alert_id: int, timestamp: float):
    async with aiosqlite.connect(settings.DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute(
            "UPDATE spread_alerts SET last_alert = ? WHERE id = ?",
            (timestamp, alert_id),
        )
        await db.commit()
