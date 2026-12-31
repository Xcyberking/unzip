import os
import re
import shutil
import subprocess
import zipfile
import tarfile
import gzip
import bz2
import lzma
from pathlib import Path

from config import (
    MAX_EXTRACTED_SIZE_GB,
    MAX_FILES_PER_ARCHIVE,
    MAX_ARCHIVE_SIZE_GB,
)


class ExtractError(Exception):
    """Raised for user-facing extraction problems."""


# ---- format detection -------------------------------------------------------

SINGLE_EXTS = (
    ".zip", ".rar", ".7z", ".tar",
    ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
    ".gz", ".bz2", ".xz",
)

# multipart patterns: .part1.rar / .part01.rar / .7z.001 / .zip.001
MULTIPART_RE = re.compile(
    r"\.(?:part\d+\.rar|7z\.\d{3}|zip\.\d{3}|rar\.\d{3})$",
    re.IGNORECASE,
)


def is_archive(name: str) -> bool:
    """Return True if `name` looks like a supported archive (incl. multipart)."""
    if not name:
        return False
    n = name.lower()
    if MULTIPART_RE.search(n):
        return True
    return any(n.endswith(ext) for ext in SINGLE_EXTS)


def natural_key(s: str):
    """Sort key so file2 comes before file10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


# ---- safety -----------------------------------------------------------------

def safe_join(base: Path, target: str) -> Path:
    """Join `target` under `base`, blocking path traversal."""
    base_res = base.resolve()
    # Normalize Windows separators inside zip names
    target_clean = target.replace("\\", "/").lstrip("/")
    p = (base_res / target_clean).resolve()
    if base_res != p and base_res not in p.parents:
        raise ExtractError(f"Path traversal blocked: {target}")
    return p


def check_archive_limits(path: Path):
    size_gb = path.stat().st_size / (1024 ** 3)
    if size_gb > MAX_ARCHIVE_SIZE_GB:
        raise ExtractError(
            f"Archive too large: {size_gb:.2f} GB (max {MAX_ARCHIVE_SIZE_GB} GB)"
        )


def _check_file_limits(file_count: int, total_size: int):
    if file_count > MAX_FILES_PER_ARCHIVE:
        raise ExtractError(
            f"Too many files in archive: {file_count} (max {MAX_FILES_PER_ARCHIVE})"
        )
    max_bytes = MAX_EXTRACTED_SIZE_GB * (1024 ** 3)
    if total_size > max_bytes:
        raise ExtractError(
            f"Extracted size {total_size / (1024**3):.2f} GB exceeds "
            f"limit of {MAX_EXTRACTED_SIZE_GB} GB"
        )


# ---- per-format extractors --------------------------------------------------

def _extract_zip(src: Path, dst: Path, password=None):
    try:
        with zipfile.ZipFile(src) as zf:
            infos = zf.infolist()
            _check_file_limits(
                len(infos), sum(i.file_size for i in infos)
            )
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
    # Prefer system unrar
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
    # Fallback to rarfile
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
        if password:
            cmd.insert(3, f"-p{password}")
        else:
            cmd.insert(3, "-p")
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


# ---- public entrypoint ------------------------------------------------------

def extract_archive(src: Path, dst: Path, password: str | None = None) -> list[Path]:
    """
    Extract `src` into `dst`. Returns sorted list of extracted files.
    Raises ExtractError on any user-facing problem.
    """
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
