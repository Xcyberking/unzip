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
    MAX_EXTRACTED_SIZE_GB, MAX_FILES_PER_ARCHIVE,
    MAX_ARCHIVE_SIZE_GB,
)

class ExtractError(Exception):
    pass

ARCHIVE_EXTS = (
    ".zip", ".rar", ".7z", ".tar", ".tar.gz", ".tgz",
    ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
    ".gz", ".bz2", ".xz",
)

MULTIPART_RE = re.compile(r"\.(part\d+\.rar|7z\.\d{3}|zip\.\d{3})$", re.IGNORECASE)

def is_archive(name: str) -> bool:
    n = name.lower()
    if MULTIPART_RE.search(n):
        return True
    return any(n.endswith(ext) for ext in ARCHIVE_EXTS)

def safe_join(base: Path, target: str) -> Path:
    p = (base / target).resolve()
    if not str(p).startswith(str(base.resolve())):
        raise ExtractError(f"Path traversal blocked: {target}")
    return p

def check_limits(path: Path):
    size_gb = path.stat().st_size / (1024**3)
    if size_gb > MAX_ARCHIVE_SIZE_GB:
        raise ExtractError(
            f"Archive too large: {size_gb:.2f} GB (max {MAX_ARCHIVE_SIZE_GB} GB)"
        )

def _extract_zip(src: Path, dst: Path, password=None):
    with zipfile.ZipFile(src) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES_PER_ARCHIVE:
            raise ExtractError(f"Too many files: {len(infos)}")
        total = sum(i.file_size for i in infos)
        if total > MAX_EXTRACTED_SIZE_GB * (1024**3):
            raise ExtractError("Extracted size exceeds limit")
        pwd = password.encode() if password else None
        for info in infos:
            target = safe_join(dst, info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            if info.is_dir():
                continue
            try:
                with zf.open(info, pwd=pwd) as f, open(target, "wb") as out:
                    shutil.copyfileobj(f, out)
            except RuntimeError as e:
                if "encrypted" in str(e).lower() or "password" in str(e).lower():
                    raise ExtractError("Wrong password or password required")
                raise

def _extract_tar(src: Path, dst: Path):
    mode = "r:*"
    with tarfile.open(src, mode) as tf:
        members = tf.getmembers()
        if len(members) > MAX_FILES_PER_ARCHIVE:
            raise ExtractError(f"Too many files: {len(members)}")
        total = sum(m.size for m in members)
        if total > MAX_EXTRACTED_SIZE_GB * (1024**3):
            raise ExtractError("Extracted size exceeds limit")
        for m in members:
            target = safe_join(dst, m.name)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(m)
            if f:
                with open(target, "wb") as out:
                    shutil.copyfileobj(f, out)

def _extract_rar(src: Path, dst: Path, password=None):
    if shutil.which("unrar"):
        cmd = ["unrar", "x", "-o+", "-p-"]
        if password:
            cmd = ["unrar", "x", "-o+", f"-p{password}"]
        cmd += [str(src), str(dst)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            if "password" in r.stderr.lower() or "encrypted" in r.stderr.lower():
                raise ExtractError("Wrong password or password required")
            raise ExtractError(f"unrar failed: {r.stderr.strip()[:200]}")
        return
    try:
        import rarfile
        with rarfile.RarFile(src) as rf:
            if password:
                rf.setpassword(password)
            rf.extractall(dst)
    except Exception as e:
        raise ExtractError(f"RAR extraction failed: {e}")

def _extract_7z(src: Path, dst: Path, password=None):
    if shutil.which("7z"):
        cmd = ["7z", "x", "-y", f"-o{dst}"]
        if password:
            cmd += [f"-p{password}"]
        else:
            cmd += ["-p"]
        cmd += [str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            if "password" in r.stderr.lower() or "wrong password" in r.stderr.lower():
                raise ExtractError("Wrong password or password required")
            raise ExtractError(f"7z failed: {r.stderr.strip()[:200]}")
        return
    try:
        import py7zr
        with py7zr.SevenZipFile(src, mode="r", password=password) as z:
            z.extractall(dst)
    except Exception as e:
        raise ExtractError(f"7z extraction failed: {e}")

def _extract_gz(src: Path, dst: Path):
    out = dst / (src.name[:-3] if src.name.lower().endswith(".gz") else src.stem)
    with gzip.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def _extract_bz2(src: Path, dst: Path):
    out = dst / (src.name[:-4] if src.name.lower().endswith(".bz2") else src.stem)
    with bz2.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def _extract_xz(src: Path, dst: Path):
    out = dst / (src.name[:-3] if src.name.lower().endswith(".xz") else src.stem)
    with lzma.open(src, "rb") as f, open(out, "wb") as o:
        shutil.copyfileobj(f, o)

def extract_archive(src: Path, dst: Path, password=None) -> list[Path]:
    """Extract archive. Returns list of extracted files."""
    dst.mkdir(parents=True, exist_ok=True)
    check_limits(src)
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
    return sorted(files, key=lambda p: natural_key(str(p)))

def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]