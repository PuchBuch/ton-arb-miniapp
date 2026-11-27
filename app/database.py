import aiosqlite
from app.config import settings

async def init_db():
    async with aiosqlite.connect(settings.DB_PATH) as db:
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
        await db.execute(
            "UPDATE alerts SET last_alert = ? WHERE id = ?", (timestamp, alert_id)
        )
        await db.commit()
