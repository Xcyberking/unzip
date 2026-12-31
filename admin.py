from pyrogram import filters
from pyrogram.types import Message
from config import ADMINS
from database import get_conn
import psutil, shutil
from pathlib import Path
from config import DATABASE_PATH

async def is_admin(_, __, message: Message) -> bool:
    return message.from_user and message.from_user.id in ADMINS

admin_filter = filters.create(is_admin)

async def stats_handler(client, message):
    db = await get_conn()
    try:
        cur = await db.execute("SELECT COUNT(*) c FROM users")
        total = (await cur.fetchone())["c"]
        cur = await db.execute("SELECT COUNT(*) c FROM subscriptions WHERE plan!='free'")
        prem = (await cur.fetchone())["c"]
        cur = await db.execute("SELECT COUNT(*) c FROM downloads WHERE status='success'")
        ok = (await cur.fetchone())["c"]
        cur = await db.execute("SELECT COUNT(*) c FROM downloads WHERE status='failed'")
        fail = (await cur.fetchone())["c"]
    finally:
        await db.close()
    mem = psutil.virtual_memory()
    disk = shutil.disk_usage(Path(DATABASE_PATH).parent)
    text = (
        f"**📊 Admin Stats**\n"
        f"Users: {total}\nPremium: {prem}\n"
        f"Extractions OK: {ok} | Failed: {fail}\n"
        f"CPU: {psutil.cpu_percent()}%\n"
        f"RAM: {mem.used/1e9:.2f}/{mem.total/1e9:.2f} GB\n"
        f"Disk: {disk.used/1e9:.2f}/{disk.total/1e9:.2f} GB"
    )
    await message.reply_text(text)