"""
Advanced Telegram File Unzip Bot — single-file build.
Runtime: Python 3.12 | Pyrofork | aiosqlite | Render Background Worker
"""
import asyncio
import gzip
import bz2
import lzma
import logging
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
import psutil
from dotenv import load_dotenv
from humanize import naturalsize
from pyrogram import Client, filters, idle
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# --------------------------------------------------------------------------- #
# CONFIG
# --------------------------------------------------------------------------- #

load_dotenv()

def _int(key, default):
    try:
        return int(os.getenv(key, default))
    except (TypeError, ValueError):
        return int(default)

API_ID = _int("API_ID", 0)
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = [int(x) for x in os.getenv("ADMINS", "").split(",") if x.strip().isdigit()]

DATABASE_PATH = os.getenv("DATABASE_PATH", "/var/data/unzip_bot.db")
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "/var/data/downloads"))
EXTRACT_DIR = Path(os.getenv("EXTRACT_DIR", "/var/data/extracted"))

MAX_CONCURRENT_TASKS = _int("MAX_CONCURRENT_TASKS", 3)
MAX_ARCHIVE_SIZE_GB = _int("MAX_ARCHIVE_SIZE_GB", 2)
MAX_EXTRACTED_SIZE_GB = _int("MAX_EXTRACTED_SIZE_GB", 5)
MAX_FILES_PER_ARCHIVE = _int("MAX_FILES_PER_ARCHIVE", 500)
MAX_OUTPUT_FILES = _int("MAX_OUTPUT_FILES", 500)
MAX_OUTPUT_FILE_SIZE_MB = _int("MAX_OUTPUT_FILE_SIZE_MB", 1900)
TEMP_FILE_RETENTION_HOURS = _int("TEMP_FILE_RETENTION_HOURS", 6)

FREE_DAILY_LIMIT = _int("FREE_DAILY_LIMIT", 1)
PREMIUM_DAILY_LIMIT = _int("PREMIUM_DAILY_LIMIT", 15)
ULTRA_DAILY_LIMIT = _int("ULTRA_DAILY_LIMIT", 50)

LOGS_CHANNEL = os.getenv("LOGS_CHANNEL", "")
UPI_ID = os.getenv("UPI_ID", "")
ADMIN_CONTACT = os.getenv("ADMIN_CONTACT", "")

TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

PLAN_LIMITS = {
    "free":    {"daily": FREE_DAILY_LIMIT,    "max_gb": 1},
    "premium": {"daily": PREMIUM_DAILY_LIMIT, "max_gb": 2},
    "ultra":   {"daily": ULTRA_DAILY_LIMIT,   "max_gb": 2},
}

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
log = logging.getLogger("bot")

def ensure_dirs():
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)

def validate_config():
    missing = [k for k, v in {
        "API_ID": API_ID, "API_HASH": API_HASH, "BOT_TOKEN": BOT_TOKEN,
    }.items() if not v]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")

# --------------------------------------------------------------------------- #
# DATABASE
# --------------------------------------------------------------------------- #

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

# --------------------------------------------------------------------------- #
# EXTRACTORS
# --------------------------------------------------------------------------- #

class ExtractError(Exception):
    pass

SINGLE_EXTS = (
    ".zip", ".rar", ".7z", ".tar",
    ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
    ".gz", ".bz2", ".xz",
)
MULTIPART_RE = re.compile(r"\.(?:part\d+\.rar|7z\.\d{3}|zip\.\d{3}|rar\.\d{3})$", re.IGNORECASE)

def is_archive(name: str) -> bool:
    if not name:
        return False
    n = name.lower()
    if MULTIPART_RE.search(n):
        return True
    return any(n.endswith(ext) for ext in SINGLE_EXTS)

def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]

def safe_join(base: Path, target: str) -> Path:
    base_res = base.resolve()
    target_clean = target.replace("\\", "/").lstrip("/")
    p = (base_res / target_clean).resolve()
    if base_res != p and base_res not in p.parents:
        raise ExtractError(f"Path traversal blocked: {target}")
    return p

def check_archive_limits(path: Path):
    size_gb = path.stat().st_size / (1024 ** 3)
    if size_gb > MAX_ARCHIVE_SIZE_GB:
        raise ExtractError(f"Archive too large: {size_gb:.2f} GB (max {MAX_ARCHIVE_SIZE_GB} GB)")

def _check_file_limits(file_count: int, total_size: int):
    if file_count > MAX_FILES_PER_ARCHIVE:
        raise ExtractError(f"Too many files: {file_count} (max {MAX_FILES_PER_ARCHIVE})")
    max_bytes = MAX_EXTRACTED_SIZE_GB * (1024 ** 3)
    if total_size > max_bytes:
        raise ExtractError(f"Extracted size exceeds {MAX_EXTRACTED_SIZE_GB} GB limit")

def _extract_zip(src: Path, dst: Path, password=None):
    try:
        with zipfile.ZipFile(src) as zf:
            infos = zf.infolist()
            _check_file_limits(len(infos), sum(i.file_size for i in infos))
            pwd = password.encode() if password else None
            for info in infos:
                if info.is_dir():
                    continue
                target = safe_join(dst, info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with zf.open(info, pwd=pwd) as f, open(target, "wb") as out:
                        shutil.copyfileobj(f, out)
                except RuntimeError as e:
                    msg = str(e).lower()
                    if "encrypted" in msg or "password" in msg:
                        raise ExtractError("Wrong password or password required")
                    raise
    except zipfile.BadZipFile:
        raise ExtractError("Corrupted ZIP archive")

def _extract_tar(src: Path, dst: Path):
    try:
        with tarfile.open(src, "r:*") as tf:
            members = tf.getmembers()
            _check_file_limits(len(members), sum(m.size for m in members))
            for m in members:
                if m.isdir():
                    safe_join(dst, m.name).mkdir(parents=True, exist_ok=True)
                    continue
                if not m.isfile():
                    continue
                target = safe_join(dst, m.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                f = tf.extractfile(m)
                if f:
                    with open(target, "wb") as out:
                        shutil.copyfileobj(f, out)
    except tarfile.TarError:
        raise ExtractError("Corrupted TAR archive")

def _extract_rar(src: Path, dst: Path, password=None):
    if shutil.which("unrar"):
        cmd = ["unrar", "x", "-o+"]
        cmd.append(f"-p{password}" if password else "-p-")
        cmd += [str(src), str(dst) + "/"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            out = (r.stderr + r.stdout).lower()
            if "password" in out or "encrypted" in out:
                raise ExtractError("Wrong password or password required")
            raise ExtractError(f"RAR extraction failed: {r.stderr.strip()[:200]}")
        return
    try:
        import rarfile
        with rarfile.RarFile(src) as rf:
            if password:
                rf.setpassword(password)
            rf.extractall(path=dst)
    except Exception as e:
        msg = str(e).lower()
        if "password" in msg or "encrypted" in msg:
            raise ExtractError("Wrong password or password required")
        raise ExtractError(f"RAR extraction failed: {e}")

def _extract_7z(src: Path, dst: Path, password=None):
    if shutil.which("7z"):
        cmd = ["7z", "x", "-y", f"-o{dst}", str(src)]
        cmd.insert(3, f"-p{password}" if password else "-p")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            out = (r.stderr + r.stdout).lower()
            if "password" in out or "wrong password" in out:
                raise ExtractError("Wrong password or password required")
            raise ExtractError(f"7z extraction failed: {r.stderr.strip()[:200]}")
        return
    try:
        import py7zr
        with py7zr.SevenZipFile(src, mode="r", password=password) as z:
            z.extractall(path=dst)
    except Exception as e:
        msg = str(e).lower()
        if "password" in msg or "encrypted" in msg:
            raise ExtractError("Wrong password or password required")
        raise ExtractError(f"7z extraction failed: {e}")

def _extract_gz(src: Path, dst: Path):
    out_name = src.name[:-3] if src.name.lower().endswith(".gz") else src.stem
    out = dst / out_name
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def _extract_bz2(src: Path, dst: Path):
    out_name = src.name[:-4] if src.name.lower().endswith(".bz2") else src.stem
    out = dst / out_name
    out.parent.mkdir(parents=True, exist_ok=True)
    with bz2.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def _extract_xz(src: Path, dst: Path):
    out_name = src.name[:-3] if src.name.lower().endswith(".xz") else src.stem
    out = dst / out_name
    out.parent.mkdir(parents=True, exist_ok=True)
    with lzma.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def extract_archive(src: Path, dst: Path, password: str | None = None) -> list[Path]:
    src = Path(src)
    dst = Path(dst)
    if not src.exists():
        raise ExtractError("Archive file does not exist")
    dst.mkdir(parents=True, exist_ok=True)
    check_archive_limits(src)
    name = src.name.lower()
    if name.endswith(".zip"):
        _extract_zip(src, dst, password)
    elif name.endswith(".rar"):
        _extract_rar(src, dst, password)
    elif name.endswith(".7z"):
        _extract_7z(src, dst, password)
    elif name.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        _extract_tar(src, dst)
    elif name.endswith(".gz"):
        _extract_gz(src, dst)
    elif name.endswith(".bz2"):
        _extract_bz2(src, dst)
    elif name.endswith(".xz"):
        _extract_xz(src, dst)
    else:
        raise ExtractError("Unsupported archive format")
    files = [p for p in dst.rglob("*") if p.is_file()]
    files.sort(key=lambda p: natural_key(str(p.relative_to(dst))))
    return files

# --------------------------------------------------------------------------- #
# UTILS
# --------------------------------------------------------------------------- #

def check_disk_space(path: Path, required_bytes: int) -> bool:
    _, _, free = shutil.disk_usage(path)
    return free >= required_bytes

def cleanup_old_files():
    cutoff = time.time() - TEMP_FILE_RETENTION_HOURS * 3600
    for d in (DOWNLOAD_DIR, EXTRACT_DIR):
        if not d.exists():
            continue
        for p in d.glob("*"):
            try:
                if p.stat().st_mtime < cutoff:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
            except Exception:
                pass

def format_plan(plan: str) -> str:
    return {"free": "FREE", "premium": "PREMIUM", "ultra": "ULTRA PREMIUM"}.get(plan, plan.upper())

def get_limits(plan: str) -> dict:
    return PLAN_LIMITS.get(plan, PLAN_LIMITS["free"])

# --------------------------------------------------------------------------- #
# KEYBOARDS
# --------------------------------------------------------------------------- #

def settings_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Upload Type", callback_data="set:upload_type")],
        [InlineKeyboardButton("Caption", callback_data="set:caption")],
        [InlineKeyboardButton("Thumbnail", callback_data="set:thumbnail")],
        [InlineKeyboardButton("Filename Prefix", callback_data="set:prefix")],
        [InlineKeyboardButton("Filename Suffix", callback_data="set:suffix")],
        [InlineKeyboardButton("Replace Filename", callback_data="set:fname_rep")],
        [InlineKeyboardButton("Replace Caption", callback_data="set:cap_rep")],
    ])

def upload_type_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Document", callback_data="set:ut:document"),
         InlineKeyboardButton("Media", callback_data="set:ut:media")],
        [InlineKeyboardButton("« Back", callback_data="set:back")],
    ])

def back_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("« Back", callback_data="set:back")]])

# --------------------------------------------------------------------------- #
# UPLOADER
# --------------------------------------------------------------------------- #

async def upload_one(client, chat_id, path: Path, caption="", upload_type="document"):
    for attempt in range(3):
        try:
            if upload_type == "media" and path.suffix.lower() in (
                ".jpg", ".jpeg", ".png", ".mp4", ".mov", ".webp"
            ):
                return await client.send_photo(chat_id, str(path), caption=caption)
            return await client.send_document(chat_id, str(path), caption=caption)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(2)

async def upload_all(client, chat_id, files: list[Path], upload_type="document"):
    total = len(files)
    for idx, f in enumerate(files, 1):
        cap = f"📄 {f.name}"
        status = await client.send_message(chat_id, f"⬆️ Uploading {idx}/{total}: {f.name}")
        try:
            await upload_one(client, chat_id, f, caption=cap, upload_type=upload_type)
            await status.delete()
        except Exception as e:
            await status.edit_text(f"❌ Failed to upload {f.name}: {e}")

# --------------------------------------------------------------------------- #
# BOT
# --------------------------------------------------------------------------- #

app = Client("unzip_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
sem = asyncio.Semaphore(MAX_CONCURRENT_TASKS)

def is_admin(_, __, message):
    return message.from_user and message.from_user.id in ADMINS

admin_filter = filters.create(is_admin)

@app.on_message(filters.command("start"))
async def cmd_start(client, message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.reply_text(
        "**🗜️ Advanced File Unzip Bot**\n\n"
        "Send me an archive (.zip, .rar, .7z, .tar.*, .gz, .bz2, .xz) or reply to a file with `/unzip`.\n"
        "Use /help for commands.",
        parse_mode=ParseMode.MARKDOWN,
    )

@app.on_message(filters.command("help"))
async def cmd_help(client, message):
    await message.reply_text(
        "**Commands**\n"
        "/start — Start\n/help — Help\n/unzip — Reply to archive\n"
        "/settings — Settings\n/myplan — Your plan\n"
        "/premium — Upgrade info\n/redeem CODE — Redeem code\n/cancel — Cancel"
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
        f"UPI: `{UPI_ID}`\n"
        f"Contact: {ADMIN_CONTACT}\n\n"
        f"After payment, get a redeem code from admin and use `/redeem CODE`."
    )

@app.on_message(filters.command("redeem"))
async def cmd_redeem(client, message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        return await message.reply_text("Usage: `/redeem CODE`")
    code = args[1].strip()
    db = await get_conn()
    try:
        cur = await db.execute("SELECT * FROM redeem_codes WHERE code=?", (code,))
        row = await cur.fetchone()
        if not row:
            return await message.reply_text("❌ Invalid code")
        if row["used_by"]:
            return await message.reply_text("❌ Code already used")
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
    else:
        await cb.answer("This option is managed via admin/next update", show_alert=False)

@app.on_message(filters.command("cancel"))
async def cmd_cancel(client, message):
    await message.reply_text("🚫 Cancellation requested.")

@app.on_message(filters.command("admin") & admin_filter)
async def cmd_admin(client, message):
    await message.reply_text(
        "**Admin commands**\n"
        "/stats\n/generate PLAN DAYS\n/addpremium USER_ID DAYS\n/removepremium USER_ID\n"
        "/ban USER_ID\n/unban USER_ID\n/broadcast TEXT"
    )

@app.on_message(filters.command("stats") & admin_filter)
async def cmd_stats(client, message):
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
    await message.reply_text(
        f"**📊 Stats**\nUsers: {total}\nPremium: {prem}\n"
        f"OK: {ok} | Failed: {fail}\n"
        f"CPU: {psutil.cpu_percent()}%\n"
        f"RAM: {mem.used/1e9:.2f}/{mem.total/1e9:.2f} GB\n"
        f"Disk: {disk.used/1e9:.2f}/{disk.total/1e9:.2f} GB"
    )

@app.on_message(filters.command("generate") & admin_filter)
async def cmd_generate(client, message):
    parts = message.text.split()
    if len(parts) < 3:
        return await message.reply_text("Usage: `/generate <plan> <days>`")
    plan, days = parts[1], int(parts[2])
    code = secrets.token_urlsafe(8).upper()
    db = await get_conn()
    try:
        await db.execute("INSERT INTO redeem_codes(code, plan, days) VALUES (?,?,?)", (code, plan, days))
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
    if len(parts) < 2:
        return
    uid = int(parts[1])
    db = await get_conn()
    try:
        await db.execute("UPDATE users SET is_banned=1 WHERE user_id=?", (uid,))
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Banned {uid}")

@app.on_message(filters.command("unban") & admin_filter)
async def cmd_unban(client, message):
    parts = message.text.split()
    if len(parts) < 2:
        return
    uid = int(parts[1])
    db = await get_conn()
    try:
        await db.execute("UPDATE users SET is_banned=0 WHERE user_id=?", (uid,))
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Unbanned {uid}")

@app.on_message(filters.command("broadcast") & admin_filter)
async def cmd_broadcast(client, message):
    text = message.text.split(maxsplit=1)
    if len(text) < 2:
        return await message.reply_text("Usage: `/broadcast TEXT`")
    body = text[1]
    db = await get_conn()
    try:
        cur = await db.execute("SELECT user_id FROM users")
        rows = await cur.fetchall()
    finally:
        await db.close()
    sent = 0
    for r in rows:
        try:
            await client.send_message(r["user_id"], body)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.reply_text(f"✅ Broadcast sent to {sent}/{len(rows)} users")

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
        return await message.reply_text(f"🚫 Daily limit reached ({cnt}/{limits['daily']}). Upgrade with /premium.")

    size = doc_msg.document.file_size
    if size > limits["max_gb"] * (1024 ** 3):
        return await message.reply_text(f"❌ Archive too large ({naturalsize(size)}). Max for your plan: {limits['max_gb']} GB.")
    if not check_disk_space(DOWNLOAD_DIR, size * 2 + 100 * 1024 * 1024):
        return await message.reply_text("❌ Insufficient server disk space.")

    work = DOWNLOAD_DIR / f"{uid}_{int(time.time())}"
    work.mkdir(parents=True, exist_ok=True)
    archive_path = work / fname
    ext_dir = EXTRACT_DIR / f"{uid}_{int(time.time())}"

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
                cur = await db.execute("SELECT upload_type FROM user_settings WHERE user_id=?", (uid,))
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

async def periodic_cleanup():
    while True:
        await asyncio.sleep(3600)
        cleanup_old_files()
        log.info("Periodic cleanup done")

async def main():
    ensure_dirs()
    validate_config()
    await init_db()
    cleanup_old_files()
    log.info("Starting bot...")
    await app.start()
    me = await app.get_me()
    log.info(f"Logged in as @{me.username}")
    asyncio.create_task(periodic_cleanup())
    await idle()
    await app.stop()

if __name__ == "__main__":
    asyncio.run(main())