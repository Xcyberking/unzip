import shutil, os
from pathlib import Path
from config import DOWNLOAD_DIR, EXTRACT_DIR, TEMP_FILE_RETENTION_HOURS
import time

def check_disk_space(path: Path, required_bytes: int):
    total, used, free = shutil.disk_usage(path)
    return free >= required_bytes

def cleanup_old_files():
    cutoff = time.time() - TEMP_FILE_RETENTION_HOURS * 3600
    for d in (DOWNLOAD_DIR, EXTRACT_DIR):
        for p in d.glob("*"):
            try:
                if p.stat().st_mtime < cutoff:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
            except Exception:
                pass

def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"