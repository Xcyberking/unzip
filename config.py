import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

def _int(key, default):
    try:
        return int(os.getenv(key, default))
    except ValueError:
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

def ensure_dirs():
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)

def validate():
    missing = [k for k, v in {
        "API_ID": API_ID, "API_HASH": API_HASH, "BOT_TOKEN": BOT_TOKEN
    }.items() if not v]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")