import aiosqlite
import asyncio
from datetime import datetime, timezone, timedelta
from config import DATABASE_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
    is_banned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    filename TEXT,
    size INTEGER,
    status TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id INTEGER PRIMARY KEY,
    plan TEXT DEFAULT 'free',
    expires_at TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS redeem_codes (
    code TEXT PRIMARY KEY,
    plan TEXT,
    days INTEGER,
    used_by INTEGER,
    used_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY,
    upload_type TEXT DEFAULT 'document',
    caption TEXT DEFAULT '',
    thumbnail_file_id TEXT,
    filename_prefix TEXT DEFAULT '',
    filename_suffix TEXT DEFAULT '',
    filename_replace_from TEXT DEFAULT '',
    filename_replace_to TEXT DEFAULT '',
    filename_remove_words TEXT DEFAULT '',
    caption_replace_from TEXT DEFAULT '',
    caption_replace_to TEXT DEFAULT '',
    caption_remove_words TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS force_sub_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT UNIQUE,
    added_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bot_config (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS ongoing_processes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    status TEXT,
    started_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS payment_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    plan TEXT,
    amount INTEGER,
    txn_ref TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_by INTEGER,
    reviewed_at TEXT
);
"""

async def init_db():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA busy_timeout=5000")
        await db.executescript(SCHEMA)
        await db.commit()

async def get_conn():
    db = await aiosqlite.connect(DATABASE_PATH)
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    await db.execute("PRAGMA busy_timeout=5000")
    db.row_factory = aiosqlite.Row
    return db

async def ensure_user(user_id, username, first_name):
    db = await get_conn()
    try:
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id, username, first_name) VALUES (?,?,?)",
            (user_id, username, first_name),
        )
        await db.execute(
            "INSERT OR IGNORE INTO user_settings(user_id) VALUES (?)", (user_id,)
        )
        await db.execute(
            "INSERT OR IGNORE INTO subscriptions(user_id, plan) VALUES (?, 'free')",
            (user_id,),
        )
        await db.commit()
    finally:
        await db.close()

async def get_user_plan(user_id):
    db = await get_conn()
    try:
        cur = await db.execute(
            "SELECT plan, expires_at FROM subscriptions WHERE user_id=?", (user_id,)
        )
        row = await cur.fetchone()
        if not row:
            return "free"
        plan = row["plan"]
        expires = row["expires_at"]
        if plan != "free" and expires:
            dt = datetime.fromisoformat(expires)
            if dt < datetime.now(timezone.utc):
                await db.execute(
                    "UPDATE subscriptions SET plan='free', expires_at=NULL WHERE user_id=?",
                    (user_id,),
                )
                await db.commit()
                return "free"
        return plan
    finally:
        await db.close()

async def today_count(user_id):
    db = await get_conn()
    try:
        cur = await db.execute(
            """SELECT COUNT(*) AS c FROM downloads
               WHERE user_id=? AND date(created_at)=date('now') AND status='success'""",
            (user_id,),
        )
        row = await cur.fetchone()
        return row["c"] if row else 0
    finally:
        await db.close()

async def log_download(user_id, filename, size, status):
    db = await get_conn()
    try:
        await db.execute(
            "INSERT INTO downloads(user_id, filename, size, status) VALUES (?,?,?,?)",
            (user_id, filename, size, status),
        )
        await db.commit()
    finally:
        await db.close()

async def is_banned(user_id):
    db = await get_conn()
    try:
        cur = await db.execute("SELECT is_banned FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return bool(row and row["is_banned"])
    finally:
        await db.close()