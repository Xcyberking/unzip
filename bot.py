"""
Advanced Telegram File Unzip Bot — Full Production Single-File Build
Fixes: Dummy HTTP port binding for Render + Full Interactive UI + SQLite persistence.
"""
import asyncio
import bz2
import gzip
import logging
import lzma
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
from aiohttp import web
from dotenv import load_dotenv
from humanize import naturalsize
from pyrogram import Client, filters, idle
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# --------------------------------------------------------------------------- #
# CONFIGURATION
# --------------------------------------------------------------------------- #

load_dotenv()


def _int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except (TypeError, ValueError):
        return int(default)


API_ID = _int("API_ID", 0)
API_HASH = os.getenv("API_HASH", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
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

LOGS_CHANNEL = os.getenv("LOGS_CHANNEL", "").strip()
UPI_ID = os.getenv("UPI_ID", "yourname@upi").strip()
ADMIN_CONTACT = os.getenv("ADMIN_CONTACT", "@admin").strip()
TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

PLAN_LIMITS = {
    "free": {"daily": FREE_DAILY_LIMIT, "max_gb": 1},
    "premium": {"daily": PREMIUM_DAILY_LIMIT, "max_gb": 2},
    "ultra": {"daily": ULTRA_DAILY_LIMIT, "max_gb": 2},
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
    missing = [
        k for k, v in {
            "API_ID": API_ID,
            "API_HASH": API_HASH,
            "BOT_TOKEN": BOT_TOKEN,
        }.items() if not v
    ]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")


# --------------------------------------------------------------------------- #
# DATABASE (SQLite + WAL)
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
    filename TEXT,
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


async def ensure_user(user_id: int, username: str | None, first_name: str | None):
    db = await get_conn()
    try:
        await db.execute(
            "INSERT OR IGNORE INTO users(user_id, username, first_name) VALUES (?,?,?)",
            (user_id, username, first_name),
        )
        await db.execute(
            "INSERT OR IGNORE INTO user_settings(user_id) VALUES (?)",
            (user_id,),
        )
        await db.execute(
            "INSERT OR IGNORE INTO subscriptions(user_id, plan) VALUES (?, 'free')",
            (user_id,),
        )
        await db.commit()
    finally:
        await db.close()


async def get_user_plan(user_id: int) -> str:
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
            try:
                dt = datetime.fromisoformat(expires)
                if dt < datetime.now(timezone.utc):
                    await db.execute(
                        "UPDATE subscriptions SET plan='free', expires_at=NULL WHERE user_id=?",
                        (user_id,),
                    )
                    await db.commit()
                    return "free"
            except ValueError:
                pass
        return plan
    finally:
        await db.close()


async def today_count(user_id: int) -> int:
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


async def log_download(user_id: int, filename: str, size: int, status: str):
    db = await get_conn()
    try:
        await db.execute(
            "INSERT INTO downloads(user_id, filename, size, status) VALUES (?,?,?,?)",
            (user_id, filename, size, status),
        )
        await db.commit()
    finally:
        await db.close()


async def is_banned(user_id: int) -> bool:
    db = await get_conn()
    try:
        cur = await db.execute("SELECT is_banned FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return bool(row and row["is_banned"])
    finally:
        await db.close()


async def get_user_settings(user_id: int) -> dict:
    db = await get_conn()
    try:
        cur = await db.execute("SELECT * FROM user_settings WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else {"upload_type": "document", "caption": ""}
    finally:
        await db.close()


# --------------------------------------------------------------------------- #
# EXTRACTORS (ZIP, RAR, 7Z, TAR, GZ, BZ2, XZ)
# --------------------------------------------------------------------------- #

class ExtractError(Exception):
    pass


SINGLE_EXTS = (
    ".zip", ".rar", ".7z", ".tar",
    ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
    ".gz", ".bz2", ".xz",
)
MULTIPART_RE = re.compile(r"\.(?:part\d+\.rar|7z\.\d{3}|zip\.\d{3}|rar\.\d{3})$", re.IGNORECASE)


def is_archive(name: str | None) -> bool:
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


def _extract_zip(src: Path, dst: Path, password: str | None = None):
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


def _extract_rar(src: Path, dst: Path, password: str | None = None):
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
    if shutil.which("7z"):
        cmd = ["7z", "x", "-y", f"-o{dst}", str(src)]
        cmd.insert(3, f"-p{password}" if password else "-p")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            out = (r.stderr + r.stdout).lower()
            if "password" in out or "encrypted" in out:
                raise ExtractError("Wrong password or password required")
            raise ExtractError(f"RAR/7z extraction failed: {r.stderr.strip()[:200]}")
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


def _extract_7z(src: Path, dst: Path, password: str | None = None):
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
# KEYBOARDS (Matches Screenshot + Settings)
# --------------------------------------------------------------------------- #

def archive_options_kb(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚀 Extract All", callback_data=f"act:all:{token}"),
            InlineKeyboardButton("📁 Browse Files", callback_data=f"act:browse:{token}"),
        ],
        [InlineKeyboardButton("🔐 Extract With Password", callback_data=f"act:pwd:{token}")],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"act:cancel:{token}")],
    ])


def settings_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Upload Type (Document/Media)", callback_data="set:upload_type")],
        [InlineKeyboardButton("« Close Settings", callback_data="set:close")],
    ])


def upload_type_kb():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📄 Document", callback_data="set:ut:document"),
            InlineKeyboardButton("🖼️ Media", callback_data="set:ut:media"),
        ],
        [InlineKeyboardButton("« Back", callback_data="set:back")],
    ])


# --------------------------------------------------------------------------- #
# BOT CLIENT & STATE
# --------------------------------------------------------------------------- #

app = Client(
    "unzip_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=str(Path(DATABASE_PATH).parent),
)

sem = asyncio.Semaphore(MAX_CONCURRENT_TASKS)
# Pending received archives waiting for user button click: token -> dict
pending_archives: dict[str, dict] = {}
# Active user operations for cancellation: user_id -> str (token)
active_tasks: dict[int, str] = {}


def is_admin(_, __, message: Message) -> bool:
    return bool(message.from_user and message.from_user.id in ADMINS)


admin_filter = filters.create(is_admin)


# --------------------------------------------------------------------------- #
# UPLOADER
# --------------------------------------------------------------------------- #

async def upload_one(client: Client, chat_id: int, path: Path, caption="", upload_type="document"):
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


async def upload_all(client: Client, chat_id: int, files: list[Path], upload_type="document", cancel_token=""):
    total = len(files)
    for idx, f in enumerate(files, 1):
        if active_tasks.get(chat_id) != cancel_token and cancel_token:
            return "cancelled"
        cap = f"📄 {f.name}"
        status = await client.send_message(chat_id, f"⬆️ Uploading {idx}/{total}: `{f.name}`")
        try:
            await upload_one(client, chat_id, f, caption=cap, upload_type=upload_type)
            await status.delete()
        except Exception as e:
            await status.edit_text(f"❌ Failed to upload `{f.name}`: {e}")
    return "done"


# --------------------------------------------------------------------------- #
# CORE EXTRACTION PIPELINE
# --------------------------------------------------------------------------- #

async def run_extraction(client: Client, message: Message, token: str, password: str | None = None):
    item = pending_archives.get(token)
    if not item:
        return await message.reply_text("❌ This archive session expired. Please send the file again.")

    uid = message.from_user.id
    fname = item["filename"]
    archive_path: Path = item["path"]
    ext_dir: Path = item["ext_dir"]
    size = item["size"]

    # Check limits/plan
    plan = await get_user_plan(uid)
    limits = get_limits(plan)
    cnt = await today_count(uid)
    if cnt >= limits["daily"]:
        return await message.reply_text(
            f"🚫 Daily limit reached ({cnt}/{limits['daily']}). Upgrade with /premium."
        )
    if size > limits["max_gb"] * (1024 ** 3):
        return await message.reply_text(
            f"❌ Archive too large ({naturalsize(size)}). Max for your plan: {limits['max_gb']} GB."
        )
    if not check_disk_space(EXTRACT_DIR, size * 2 + 100 * 1024 * 1024):
        return await message.reply_text("❌ Insufficient server disk space.")

    # Check if archive is likely password protected when no password given
    if password is None:
        is_pwd_needed = False
        try:
            if fname.lower().endswith(".zip"):
                with zipfile.ZipFile(archive_path) as zf:
                    is_pwd_needed = any(i.flag_bits & 0x1 for i in zf.infolist())
        except Exception:
            pass
        if is_pwd_needed:
            item["waiting_password"] = True
            return await message.reply_text(
                "🔐 **Password Required!**\nSend the password as your next message (or /cancel):",
                parse_mode=ParseMode.MARKDOWN,
            )

    status = await message.reply_text(f"📦 Extracting `{fname}`...")
    active_tasks[uid] = token

    async with sem:
        try:
            files = await asyncio.to_thread(extract_archive, archive_path, ext_dir, password)
            if not files:
                await status.edit_text("❌ Archive is empty.")
                await log_download(uid, fname, size, "failed")
                return

            if len(files) > MAX_OUTPUT_FILES:
                files = files[:MAX_OUTPUT_FILES]
                await message.reply_text(
                    f"⚠️ Archive has more than {MAX_OUTPUT_FILES} files; uploading first {MAX_OUTPUT_FILES}."
                )

            settings = await get_user_settings(uid)
            utype = settings.get("upload_type", "document")

            await status.edit_text(f"📤 Uploading {len(files)} file(s)...")
            res = await upload_all(client, uid, files, upload_type=utype, cancel_token=token)

            if res == "cancelled":
                await status.edit_text("🚫 Upload cancelled by user.")
                await log_download(uid, fname, size, "failed")
            else:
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
            active_tasks.pop(uid, None)
            # Clean extracted files, keep archive until retention cleanup
            shutil.rmtree(ext_dir, ignore_errors=True)
            pending_archives.pop(token, None)


# --------------------------------------------------------------------------- #
# COMMAND HANDLERS
# --------------------------------------------------------------------------- #

@app.on_message(filters.command("start"))
async def cmd_start(client: Client, message: Message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.reply_text(
        "**🗜️ Advanced File Unzip Bot**\n\n"
        "Send me an archive (.zip, .rar, .7z, .tar.*, .gz, .bz2, .xz) and choose an extraction option.\n"
        "You can also reply to an archive with `/unzip`.\n\n"
        "Use /help for all commands.",
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("help"))
async def cmd_help(client: Client, message: Message):
    await message.reply_text(
        "**Commands**\n"
        "• `/start` — Start bot\n"
        "• `/help` — Show help\n"
        "• `/unzip` — Reply to an archive file to extract\n"
        "• `/settings` — Personal upload settings\n"
        "• `/myplan` — Check your daily quota & plan\n"
        "• `/premium` — Upgrade to Premium\n"
        "• `/redeem CODE` — Redeem a premium code\n"
        "• `/cancel` — Cancel current extraction/password prompt",
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("myplan"))
async def cmd_myplan(client: Client, message: Message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    plan = await get_user_plan(message.from_user.id)
    count = await today_count(message.from_user.id)
    limits = get_limits(plan)
    await message.reply_text(
        f"**Plan:** {format_plan(plan)}\n"
        f"**Today's extractions:** {count}/{limits['daily']}\n"
        f"**Max archive size:** {limits['max_gb']} GB"
    )


@app.on_message(filters.command("premium"))
async def cmd_premium(client: Client, message: Message):
    await message.reply_text(
        f"**⭐ Upgrade to Premium**\n\n"
        f"💳 **UPI ID:** `{UPI_ID}`\n"
        f"👤 **Admin Contact:** {ADMIN_CONTACT}\n\n"
        f"**Plans:**\n"
        f"• Premium: {PREMIUM_DAILY_LIMIT} extractions/day (max 2 GB)\n"
        f"• Ultra Premium: {ULTRA_DAILY_LIMIT} extractions/day (max 2 GB)\n\n"
        f"After payment, get a redeem code from admin and run:\n`/redeem YOUR_CODE`",
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("redeem"))
async def cmd_redeem(client: Client, message: Message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        return await message.reply_text("Usage: `/redeem CODE`")
    code = args[1].strip()
    db = await get_conn()
    try:
        cur = await db.execute("SELECT * FROM redeem_codes WHERE code=?", (code,))
        row = await cur.fetchone()
        if not row:
            return await message.reply_text("❌ Invalid redeem code.")
        if row["used_by"]:
            return await message.reply_text("❌ This code has already been used.")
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
        await message.reply_text(
            f"✅ Activated **{format_plan(row['plan'])}** for **{row['days']} days**!",
            parse_mode=ParseMode.MARKDOWN,
        )
    finally:
        await db.close()


@app.on_message(filters.command("settings"))
async def cmd_settings(client: Client, message: Message):
    await ensure_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    settings = await get_user_settings(message.from_user.id)
    await message.reply_text(
        f"**⚙️ Settings**\nCurrent Upload Mode: `{settings.get('upload_type', 'document')}`",
        reply_markup=settings_menu(),
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("cancel"))
async def cmd_cancel(client: Client, message: Message):
    uid = message.from_user.id
    # Cancel waiting password
    for tok, item in list(pending_archives.items()):
        if item["user_id"] == uid:
            if item.get("waiting_password"):
                item["waiting_password"] = False
                pending_archives.pop(tok, None)
                shutil.rmtree(item["work_dir"], ignore_errors=True)
                return await message.reply_text("🚫 Password entry cancelled.")
    # Cancel active extraction
    if uid in active_tasks:
        active_tasks.pop(uid, None)
        return await message.reply_text("🚫 Cancellation requested. Stopping task...")
    await message.reply_text("ℹ️ No active operation to cancel.")


# --------------------------------------------------------------------------- #
# ARCHIVE RECEIVE (Screenshot UI: Extract All / Browse / Password / Cancel)
# --------------------------------------------------------------------------- #

@app.on_message(filters.document)
async def on_document(client: Client, message: Message):
    uid = message.from_user.id
    if await is_banned(uid):
        return await message.reply_text("🚫 You are banned.")
    await ensure_user(uid, message.from_user.username, message.from_user.first_name)

    fname = message.document.file_name or "archive.zip"
    if not is_archive(fname):
        return await message.reply_text("❌ Unsupported file type.")

    # If user is waiting to send password for a previously received archive
    for tok, item in list(pending_archives.items()):
        if item["user_id"] == uid and item.get("waiting_password"):
            item["waiting_password"] = False
            # Treat this text/doc message? Actually password comes as text; ignore doc here.

    size = message.document.file_size or 0
    plan = await get_user_plan(uid)
    limits = get_limits(plan)
    if size > limits["max_gb"] * (1024 ** 3):
        return await message.reply_text(
            f"❌ Archive too large ({naturalsize(size)}). Your plan max: {limits['max_gb']} GB."
        )
    if not check_disk_space(DOWNLOAD_DIR, size + 100 * 1024 * 1024):
        return await message.reply_text("❌ Insufficient server disk space.")

    token = secrets.token_hex(6)
    work_dir = DOWNLOAD_DIR / f"{uid}_{token}"
    work_dir.mkdir(parents=True, exist_ok=True)
    archive_path = work_dir / fname
    ext_dir = EXTRACT_DIR / f"{uid}_{token}"

    dl_msg = await message.reply_text(f"⬇️ Downloading `{fname}` ({naturalsize(size)})...")
    try:
        await client.download_media(message, file_name=str(archive_path))
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        return await dl_msg.edit_text(f"❌ Download failed: {e}")

    pending_archives[token] = {
        "user_id": uid,
        "filename": fname,
        "path": archive_path,
        "work_dir": work_dir,
        "ext_dir": ext_dir,
        "size": size,
        "waiting_password": False,
    }

    await dl_msg.edit_text(
        f"📦 **Archive Received:** `{fname}`\n"
        f"📊 **Size:** {naturalsize(size)}\n\n"
        f"Choose an extraction option below:",
        reply_markup=archive_options_kb(token),
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("unzip") & filters.reply)
async def cmd_unzip(client: Client, message: Message):
    replied = message.reply_to_message
    if not replied or not replied.document:
        return await message.reply_text("Reply to an archive file with `/unzip`.")
    await on_document(client, replied)


# --------------------------------------------------------------------------- #
# TEXT PASSWORD HANDLER
# --------------------------------------------------------------------------- #

@app.on_message(filters.text & ~filters.command([
    "start", "help", "unzip", "settings", "myplan", "premium", "redeem", "cancel",
    "admin", "stats", "generate", "addpremium", "removepremium", "ban", "unban", "broadcast",
]))
async def on_text(client: Client, message: Message):
    uid = message.from_user.id
    for tok, item in list(pending_archives.items()):
        if item["user_id"] == uid and item.get("waiting_password"):
            item["waiting_password"] = False
            password = message.text.strip()
            return await run_extraction(client, message, tok, password=password)


# --------------------------------------------------------------------------- #
# CALLBACK HANDLERS (Buttons)
# --------------------------------------------------------------------------- #

@app.on_callback_query(filters.regex(r"^act:"))
async def cb_archive_action(client: Client, cb: CallbackQuery):
    data = cb.data.split(":")
    action, token = data[1], data[2]
    item = pending_archives.get(token)
    if not item or item["user_id"] != cb.from_user.id:
        return await cb.answer("Expired session. Send the file again.", show_alert=True)

    if action == "cancel":
        pending_archives.pop(token, None)
        shutil.rmtree(item["work_dir"], ignore_errors=True)
        shutil.rmtree(item["ext_dir"], ignore_errors=True)
        await cb.message.edit_text("❌ Extraction cancelled.")
        return await cb.answer()

    if action == "pwd":
        item["waiting_password"] = True
        await cb.message.reply_text("🔐 Send the password as your next message (or /cancel):")
        return await cb.answer()

    if action == "all":
        await cb.message.edit_text("🚀 Starting extraction...")
        await cb.answer()
        return await run_extraction(client, cb.message, token)

    if action == "browse":
        # Extract then show file list
        await cb.answer("Extracting file list...")
        await cb.message.edit_text("📁 Extracting to browse files...")
        async with sem:
            try:
                files = await asyncio.to_thread(extract_archive, item["path"], item["ext_dir"], None)
                if not files:
                    return await cb.message.edit_text("❌ Archive is empty.")
                lines = [f"`{p.relative_to(item['ext_dir'])}` ({naturalsize(p.stat().st_size)})" for p in files[:40]]
                more = f"\n...and {len(files)-40} more files" if len(files) > 40 else ""
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🚀 Extract All Now", callback_data=f"act:all:{token}")],
                    [InlineKeyboardButton("❌ Cancel", callback_data=f"act:cancel:{token}")],
                ])
                await cb.message.edit_text(
                    f"📁 **Files in archive ({len(files)}):**\n" + "\n".join(lines) + more,
                    reply_markup=kb,
                    parse_mode=ParseMode.MARKDOWN,
                )
            except ExtractError as e:
                await cb.message.edit_text(f"❌ {e}")


@app.on_callback_query(filters.regex(r"^set:"))
async def cb_settings(client: Client, cb: CallbackQuery):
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
        await cb.answer(f"Upload mode set to {t}", show_alert=False)
        await cb.message.edit_text(f"✅ Upload mode set to `{t}`.", parse_mode=ParseMode.MARKDOWN)
    elif data == "set:back":
        settings = await get_user_settings(uid)
        await cb.message.edit_text(
            f"**⚙️ Settings**\nCurrent Upload Mode: `{settings.get('upload_type', 'document')}`",
            reply_markup=settings_menu(),
            parse_mode=ParseMode.MARKDOWN,
        )
    elif data == "set:close":
        await cb.message.delete()


# --------------------------------------------------------------------------- #
# ADMIN PANEL
# --------------------------------------------------------------------------- #

@app.on_message(filters.command("admin") & admin_filter)
async def cmd_admin(client: Client, message: Message):
    await message.reply_text(
        "**🛠️ Admin Commands**\n"
        "• `/stats` — Bot & system statistics\n"
        "• `/generate <plan> <days>` — Create redeem code (plan: premium / ultra)\n"
        "• `/addpremium <user_id> <days>` — Grant premium\n"
        "• `/removepremium <user_id>` — Revoke premium\n"
        "• `/ban <user_id>` / `/unban <user_id>`\n"
        "• `/broadcast <text>` — Send to all users",
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("stats") & admin_filter)
async def cmd_stats(client: Client, message: Message):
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
        f"**📊 Bot Statistics**\n"
        f"👥 Users: {total}\n⭐ Premium: {prem}\n"
        f"✅ Extractions OK: {ok} | ❌ Failed: {fail}\n"
        f"🖥️ CPU: {psutil.cpu_percent()}%\n"
        f"🧠 RAM: {mem.used/1e9:.2f}/{mem.total/1e9:.2f} GB\n"
        f"💾 Disk: {disk.used/1e9:.2f}/{disk.total/1e9:.2f} GB",
        parse_mode=ParseMode.MARKDOWN,
    )


@app.on_message(filters.command("generate") & admin_filter)
async def cmd_generate(client: Client, message: Message):
    parts = message.text.split()
    if len(parts) < 3:
        return await message.reply_text("Usage: `/generate <premium|ultra> <days>`")
    plan, days = parts[1].lower(), int(parts[2])
    code = secrets.token_urlsafe(8).upper()
    db = await get_conn()
    try:
        await db.execute("INSERT INTO redeem_codes(code, plan, days) VALUES (?,?,?)", (code, plan, days))
        await db.commit()
    finally:
        await db.close()
    await message.reply_text(f"✅ Redeem Code: `{code}`\nPlan: {plan} | Days: {days}", parse_mode=ParseMode.MARKDOWN)


@app.on_message(filters.command("addpremium") & admin_filter)
async def cmd_addpremium(client: Client, message: Message):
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
    await message.reply_text(f"✅ Premium added to `{uid}` for {days} days.")


@app.on_message(filters.command("removepremium") & admin_filter)
async def cmd_removepremium(client: Client, message: Message):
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
    await message.reply_text(f"✅ Removed premium from `{uid}`.")


@app.on_message(filters.command("ban") & admin_filter)
async def cmd_ban(client: Client, message: Message):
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
    await message.reply_text(f"✅ Banned `{uid}`.")


@app.on_message(filters.command("unban") & admin_filter)
async def cmd_unban(client: Client, message: Message):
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
    await message.reply_text(f"✅ Unbanned `{uid}`.")


@app.on_message(filters.command("broadcast") & admin_filter)
async def cmd_broadcast(client: Client, message: Message):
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
    await message.reply_text(f"✅ Broadcast sent to {sent}/{len(rows)} users.")


# --------------------------------------------------------------------------- #
# DUMMY HTTP HEALTH SERVER (Fixes Render "No open ports detected")
# --------------------------------------------------------------------------- #

async def start_dummy_http():
    async def health(request):
        return web.Response(text="Bot is running")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    web_app.router.add_get("/health", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    log.info(f"✅ Dummy HTTP health server started on port {port}")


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
    await start_dummy_http()
    asyncio.create_task(periodic_cleanup())
    await idle()
    await app.stop()


if __name__ == "__main__":
    asyncio.run(main())