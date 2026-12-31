import asyncio
from pathlib import Path
from pyrogram import errors
from pyrogram.types import InputMediaDocument
from progress import ProgressTracker

async def upload_file(client, chat_id, path: Path, caption="", upload_type="document", thumb=None):
    size = path.stat().st_size
    for attempt in range(3):
        try:
            if upload_type == "media" and path.suffix.lower() in (".jpg",".jpeg",".png",".mp4",".mov",".webp"):
                return await client.send_photo(chat_id, path, caption=caption)
            return await client.send_document(chat_id, path, caption=caption, thumb=thumb if thumb else None)
        except errors.FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception as e:
            if attempt == 2:
                raise
            await asyncio.sleep(2)

async def upload_all(client, chat_id, files: list[Path], upload_type="document", caption_template="", thumb=None):
    total = len(files)
    for idx, f in enumerate(files, 1):
        cap = caption_template.replace("{filename}", f.name) if caption_template else f"📄 {f.name}"
        status = await client.send_message(chat_id, f"Uploading {idx}/{total}: {f.name}")
        try:
            await upload_file(client, chat_id, f, caption=cap, upload_type=upload_type, thumb=thumb)
        except Exception as e:
            await status.edit_text(f"❌ Failed to upload {f.name}: {e}")
            continue
        await status.delete()