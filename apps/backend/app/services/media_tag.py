"""Tag media files with numbered overlays using ffmpeg."""

import asyncio
import logging
import os
import tempfile
import uuid

import httpx

logger = logging.getLogger("media_tag")

BASE_URL = "https://api.scalelab.win"


async def download_media(url: str, dest: str) -> bool:
    """Download a media file to dest."""
    if url.startswith("/media/"):
        url = BASE_URL + url
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                with open(dest, "wb") as f:
                    f.write(resp.content)
                return True
    except Exception as e:
        logger.error("Failed to download %s: %s", url, e)
    return False


async def _probe_width(path: str) -> int:
    """Get image/video width using ffprobe."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width", "-of", "csv=p=0", path]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
        return int(stdout.decode().strip())
    except Exception:
        return 1080  # fallback


async def tag_image(input_path: str, tag_number: int, output_path: str) -> bool:
    """Overlay a numbered tag on the top-left corner of an image using ffmpeg.

    Tag size is proportional to image width (~4.5%).
    """
    w = await _probe_width(input_path)
    pad = max(6, int(w * 0.015))
    box = max(20, int(w * 0.045))
    fs = max(12, int(w * 0.03))
    tx = pad + (box - fs) // 2 + 2
    ty = pad + (box - fs) // 2 - 1
    filter_str = (
        f"drawbox=x={pad}:y={pad}:w={box}:h={box}:color=black@0.7:t=fill,"
        f"drawtext=text='{tag_number}':"
        f"fontsize={fs}:fontcolor=white:"
        f"x={tx}:y={ty}:"
        f"fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    )
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-vf", filter_str,
        "-q:v", "2",
        output_path,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode != 0:
            logger.warning("ffmpeg tag failed: %s", stderr.decode()[-200:])
            return False
        return True
    except Exception as e:
        logger.error("ffmpeg error: %s", e)
        return False


async def tag_video(input_path: str, tag_number: int, output_path: str) -> bool:
    """Overlay a numbered tag on the top-left corner of a video."""
    w = await _probe_width(input_path)
    pad = max(6, int(w * 0.015))
    box = max(20, int(w * 0.045))
    fs = max(12, int(w * 0.03))
    tx = pad + (box - fs) // 2 + 2
    ty = pad + (box - fs) // 2 - 1
    filter_str = (
        f"drawbox=x={pad}:y={pad}:w={box}:h={box}:color=black@0.7:t=fill,"
        f"drawtext=text='{tag_number}':"
        f"fontsize={fs}:fontcolor=white:"
        f"x={tx}:y={ty}:"
        f"fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    )
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-vf", filter_str,
        "-c:a", "copy",
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        output_path,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
        if proc.returncode != 0:
            logger.warning("ffmpeg video tag failed: %s", stderr.decode()[-200:])
            return False
        return True
    except Exception as e:
        logger.error("ffmpeg video error: %s", e)
        return False


async def prepare_tagged_media(
    media_urls: list[dict],
) -> list[dict]:
    """Download and tag a list of media files.

    Args:
        media_urls: [{"url": str, "type": "photo"|"video", "tag": int}]

    Returns:
        [{"type": "photo"|"video", "path": str, "tag": int}]
        Files in a temp dir — caller must clean up.
    """
    tmp_dir = tempfile.mkdtemp(prefix="scalelab_brief_")
    results = []

    for item in media_urls:
        url = item["url"]
        tag = item["tag"]
        media_type = item.get("type", "photo")
        ext = ".mp4" if media_type == "video" else ".jpg"

        raw_path = os.path.join(tmp_dir, f"raw_{tag}{ext}")
        tagged_path = os.path.join(tmp_dir, f"tagged_{tag}{ext}")

        ok = await download_media(url, raw_path)
        if not ok:
            logger.warning("Skipping media %d: download failed", tag)
            continue

        if media_type == "video":
            tagged = await tag_video(raw_path, tag, tagged_path)
        else:
            tagged = await tag_image(raw_path, tag, tagged_path)

        if tagged and os.path.exists(tagged_path):
            results.append({"type": media_type, "path": tagged_path, "tag": tag})
        else:
            # Fallback: use raw file without tag
            results.append({"type": media_type, "path": raw_path, "tag": tag})

    return results
