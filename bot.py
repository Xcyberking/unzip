import asyncio, logging, os, shutil
from pathlib import Path
from datetime import datetime, timezone
from pyrogram import Client, filters, idle
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.enums import ParseMode

import config
from config import (
    API_ID, API_HASH, BOT_TOKEN, ADMINS, DOWNLOAD_DIR, EXTRACT_DIR,
    MAX_CONCURRENT_TASKS, FREE_DAILY_LIMIT,
)
from database import (
    init_db, ensure_user, get_user_plan, today_count,
    log_download, is_banned, get_conn,
)
from extractors import is_archive, extract_archive, ExtractError
from subscription import get_limits, format_plan
from settings_kb import settings_menu, upload_type_kb, back_kb
from uploader import upload_all
from utils import check_disk_space, cleanup_old_files, format_bytes
from admin import stats_handler, admin_filter

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
log = logging.getLogger("bot")

sem = asyncio.Semaphore(MAX_CONCURRENT_TASKS)

app = Client(
    "unzip_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
)

@app.on_message(filters.command("start"))
async def cmd_start(client, message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.reply_text(
        "**🗜️ Advanced File Unzip Bot**\n\n"
        "Send me an archive (.zip, .rar, .7z, .tar.*, .gz, .bz2, .xz) and I'll extract it.\n"
        "Reply to a file with `/unzip` to extract it.\n"
        "Use /help for more.",
        parse_mode=ParseMode.MARKDOWN,
    )

@app.on_message(filters.command("help"))
async def cmd_help(client, message):
    await message.reply_text(
        "**Commands**\n"
        "/start — Start\n/help — Help\n/unzip — Reply to archive\n"
        "/settings — Personal settings\n/myplan — Your plan\n"
        "/premium — Upgrade\n/redeem — Redeem code\n/cancel — Cancel current task"
    )

@app.on_message(filters.command("myplan"))
async def cmd_myplan(client, message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    plan = await get_user_plan(message.from_user.id)
    count = await today_count(message.from_user.id)
    limits = get_limits(plan)
    await message.reply_text(
        f"**Plan:** {format_plan(plan)}\n"
        f"**Today's extractions:** {count}/{limits['daily']}\n"
        f"**Max archive:** {limits['max_gb']} GB"
    )

@app.on_message(filters.command("premium"))
async def cmd_premium(client, message):
    await message.reply_text(
        f"**Upgrade to Premium**\n\n"
        f"Contact: {config.ADMIN_CONTACT}\n"
        f"UPI: `{config.UPI_ID}`\n\n"
        f"Send payment & submit Txn ID via /redeem or contact admin."
    )

@app.on_message(filters.command("redeem"))
async def cmd_redeem(client, message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.reply_text("Usage: `/redeem CODE`")
        return
    code = args[1].strip()
    db = await get_conn()
    try:
        cur = await db.execute("SELECT * FROM redeem_codes WHERE code=?", (code,))
        row = await cur.fetchone()
        if not row:
            await message.reply_text("❌ Invalid code")
            return
        if row["used_by"]:
            await message.reply_text("❌ Code already used")
            return
        from datetime import datetime, timedelta, timezone
        expires = datetime.now(timezone.utc) + timedelta(days=row["days"])
        await db.execute(
            "UPDATE redeem_codes SET used_by=?, used_at=CURRENT_TIMESTAMP WHERE code=?",
            (message.from_user.id, code),
        )
        await db.execute(
            "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, expires_at=excluded.expires_at",
            (message.from_user.id, row["plan"], expires.isoformat()),
        )
        await db.commit()
        await message.reply_text(f"✅ Activated {format_plan(row['plan'])} for {row['days']} days!")
    finally:
        await db.close()

@app.on_message(filters.command("settings"))
async def cmd_settings(client, message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.reply_text("**⚙️ Settings**", reply_markup=settings_menu())

@app.on_callback_query(filters.regex(r"^set:"))
async def cb_settings(client, cb):
    data = cb.data
    uid = cb.from_user.id
    db = await get_conn()
    try:
        cur = await db.execute("SELECT * FROM user_settings WHERE user_id=?", (uid,))
        s = await cur.fetchone()
    finally:
        await db.close()
    if data == "set:upload_type":
        await cb.message.edit_text("Choose upload type:", reply_markup=upload_type_kb())
    elif data.startswith("set:ut:"):
        t = data.split(":")[2]
        db = await get_conn()
        try:
            await db.execute("UPDATE user_settings SET upload_type=? WHERE user_id=?", (t, uid))
            await db.commit()
        finally:
            await db.close()
        await cb.answer(f"Set to {t}")
    elif data == "set:back":
        await cb.message.edit_text("**⚙️ Settings**", reply_markup=settings_menu())

@app.on_message(filters.command("cancel"))
async def cmd_cancel(client, message):
    await message.reply_text("🚫 Cancellation requested. Current extraction will be skipped if possible.")

@app.on_message(filters.command("admin") & admin_filter)
async def cmd_admin(client, message):
    await message.reply_text(
        "**Admin commands**\n"
        "/stats — Bot stats\n"
        "/generate PLAN DAYS — Create redeem code\n"
        "/addpremium USER_ID DAYS — Grant premium\n"
        "/removepremium USER_ID — Revoke\n"
        "/ban USER_ID | /unban USER_ID\n"
        "/broadcast TEXT — Send to all users"
    )

@app.on_message(filters.command("stats") & admin_filter)
async def cmd_stats(client, message):
    await stats_handler(client, message)

@app.on_message(filters.command("generate") & admin_filter)
async def cmd_generate(client, message):
    parts = message.text.split()
    if len(parts) < 3:
        await message.reply_text("Usage: `/generate <plan> <days>`")
        return
    plan, days = parts[1], int(parts[2])
    import secrets
    code = secrets.token_urlsafe(8).upper()
    db = await get_conn()
    try:
        await db.execute(
            "INSERT INTO redeem_codes(code, plan, days) VALUES (?,?,?)",
            (code, plan, days),
        )
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Code: `{code}` ({plan}, {days}d)")

@app.on_message(filters.command("addpremium") & admin_filter)
async def cmd_addpremium(client, message):
    parts = message.text.split()
    if len(parts) < 3:
        return await message.reply_text("Usage: `/addpremium <user_id> <days>`")
    uid, days = int(parts[1]), int(parts[2])
    from datetime import datetime, timedelta, timezone
    exp = datetime.now(timezone.utc) + timedelta(days=days)
    db = await get_conn()
    try:
        await db.execute(
            "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, expires_at=excluded.expires_at",
            (uid, "premium", exp.isoformat()),
        )
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Premium added to {uid} for {days} days")

@app.on_message(filters.command("removepremium") & admin_filter)
async def cmd_removepremium(client, message):
    parts = message.text.split()
    if len(parts) < 2:
        return
    uid = int(parts[1])
    db = await get_conn()
    try:
        await db.execute("UPDATE subscriptions SET plan='free', expires_at=NULL WHERE user_id=?", (uid,))
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Removed premium from {uid}")

@app.on_message(filters.command("ban") & admin_filter)
async def cmd_ban(client, message):
    parts = message.text.split()
    if len(parts) < 2: return
    uid = int(parts[1])
    db = await get_conn()
    try:
        await db.execute("UPDATE users SET is_banned=1 WHERE user_id=?", (uid,))
        await db.commit()
    finally: await db.close()
    await message.reply_text(f"✅ Banned {uid}")

@app.on_message(filters.command("unban") & admin_filter)
async def cmd_unban(client, message):
    parts = message.text.split()
    if len(parts) < 2: return
    uid = int(parts[1])
    db = await get_conn()
    try:
        await db.execute("UPDATE users SET is_banned=0 WHERE user_id=?", (uid,))
        await db.commit()
    finally: await db.close()
    await message.reply_text(f"✅ Unbanned {uid}")

@app.on_message(filters.command("broadcast") & admin_filter)
async def cmd_broadcast(client, message):
    db = await get_conn()
    try:
        cur = await db.execute("SELECT user_id FROM users")
        rows = await cur.fetchall()
    finally: await db.close()
    text = message.text.split(maxsplit=1)
    if len(text) < 2:
        return await message.reply_text("Usage: `/broadcast TEXT`")
    body = text[1]
    for r in rows:
        try:
            await client.send_message(r["user_id"], body)
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.reply_text(f"✅ Broadcast sent to {len(rows)} users")

async def process_archive(client, message, doc_msg):
    uid = message.from_user.id
    if await is_banned(uid):
        return await message.reply_text("🚫 You are banned.")
    await ensure_user(uid, message.from_user.username, message.from_user.first_name)

    fname = doc_msg.document.file_name or "archive.zip"
    if not is_archive(fname):
        return await message.reply_text("❌ Unsupported file type.")

    plan = await get_user_plan(uid)
    limits = get_limits(plan)
    cnt = await today_count(uid)
    if cnt >= limits["daily"]:
        return await message.reply_text(
            f"🚫 Daily limit reached ({cnt}/{limits['daily']}). Upgrade with /premium."
        )

    size = doc_msg.document.file_size
    if size > limits["max_gb"] * (1024**3):
        return await message.reply_text(
            f"❌ Archive too large ({format_bytes(size)}). Max for your plan: {limits['max_gb']} GB."
        )
    if not check_disk_space(DOWNLOAD_DIR, size * 2 + 100*1024*1024):
        return await message.reply_text("❌ Insufficient server disk space.")

    work = DOWNLOAD_DIR / f"{uid}_{int(datetime.now().timestamp())}"
    work.mkdir(parents=True, exist_ok=True)
    archive_path = work / fname
    ext_dir = EXTRACT_DIR / f"{uid}_{int(datetime.now().timestamp())}"

    status = await message.reply_text(f"⬇️ Downloading {fname}...")
    async with sem:
        try:
            await client.download_media(doc_msg, file_name=str(archive_path))
            await status.edit_text(f"📦 Extracting {fname}...")
            files = await asyncio.to_thread(extract_archive, archive_path, ext_dir)
            if not files:
                await status.edit_text("❌ Archive is empty.")
                await log_download(uid, fname, size, "failed")
                return
            await status.edit_text(f"📤 Uploading {len(files)} file(s)...")
            db = await get_conn()
            try:
                cur = await db.execute("SELECT * FROM user_settings WHERE user_id=?", (uid,))
                s = await cur.fetchone()
            finally:
                await db.close()
            utype = s["upload_type"] if s else "document"
            await upload_all(client, uid, files, upload_type=utype)
            await status.edit_text(f"✅ Extracted and sent {len(files)} file(s)!")
            await log_download(uid, fname, size, "success")
        except ExtractError as e:
            await status.edit_text(f"❌ {e}")
            await log_download(uid, fname, size, "failed")
        except Exception as e:
            log.exception("Extraction error")
            await status.edit_text(f"❌ Error: {e}")
            await log_download(uid, fname, size, "failed")
        finally:
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(ext_dir, ignore_errors=True)

@app.on_message(filters.document)
async def on_doc(client, message):
    if is_archive(message.document.file_name or ""):
        await process_archive(client, message, message)

@app.on_message(filters.command("unzip") & filters.reply)
async def cmd_unzip(client, message):
    replied = message.reply_to_message
    if not replied or not replied.document:
        return await message.reply_text("Reply to an archive file with `/unzip`.")
    await process_archive(client, message, replied)

async def main():
    config.ensure_dirs()
    config.validate()
    await init_db()
    cleanup_old_files()
    log.info("Starting bot...")
    await app.start()
    me = await app.get_me()
    log.info(f"Logged in as @{me.username}")
    asyncio.create_task(periodic_cleanup())
    await idle()
    await app.stop()

async def periodic_cleanup():
    while True:
        await asyncio.sleep(3600)
        cleanup_old_files()
        log.info("Periodic cleanup done")

if __name__ == "__main__":
    asyncio.run(main())