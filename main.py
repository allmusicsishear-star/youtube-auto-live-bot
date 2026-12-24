import os
import asyncio
import logging
import json
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import gdown
from fastapi import FastAPI, Request
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Environment Variables
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
RTMP_URL = os.environ["RTMP_URL"].rstrip("/")
STREAM_KEY = os.environ["STREAM_KEY"]

VIDEO_PATH = Path("/tmp/drive_video.mp4")
PAUSE_PATH = Path("/tmp/pause_screen.mp4")
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# Application
app = FastAPI()
bot_app = Application.builder().token(BOT_TOKEN).build()

stream_process = None
stream_mode = "off"  # off, playing, paused
video_duration = 0.0
video_position = 0.0
video_started_at = None
control_lock = asyncio.Lock()


def is_owner(user_id):
    return user_id == OWNER_ID


def valid_drive_url(url):
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in ["drive.google.com", "docs.google.com"]
        )
    except Exception:
        return False


def download_drive_video(url):
    if VIDEO_PATH.exists():
        VIDEO_PATH.unlink()

    result = gdown.download(url=url, output=str(VIDEO_PATH), quiet=True)
    if result is not None and VIDEO_PATH.exists() and VIDEO_PATH.stat().st_size > 0:
        return True

    if VIDEO_PATH.exists():
        VIDEO_PATH.unlink()
    return False


def probe_video(path):
    """Return duration, width, height and frame rate using ffprobe."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,r_frame_rate:format=duration",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    data = json.loads(result.stdout)
    stream = data["streams"][0]
    duration = float(data.get("format", {}).get("duration", 0) or 0)
    width = int(stream["width"])
    height = int(stream["height"])
    rate = stream.get("r_frame_rate", "30/1")
    try:
        numerator, denominator = rate.split("/")
        fps = float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    if fps <= 0 or fps > 60:
        fps = 30.0
    return duration, width, height, fps


def create_pause_screen(width, height, fps):
    """Create a short black pause clip with text and silent AAC audio."""
    if not Path(FONT_PATH).exists():
        raise RuntimeError("Pause-screen font is missing in the container")

    fps_text = f"{fps:.3f}".rstrip("0").rstrip(".")
    video_filter = (
        f"drawtext=fontfile={FONT_PATH}:text='STREAM PAUSED':"
        "fontcolor=white:fontsize=h/16:x=(w-text_w)/2:y=(h-text_h)/2-25,"
        f"drawtext=fontfile={FONT_PATH}:text='WE WILL BE BACK SHORTLY':"
        "fontcolor=white:fontsize=h/32:x=(w-text_w)/2:y=(h-text_h)/2+55"
    )

    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            f"color=c=black:s={width}x{height}:r={fps_text}:d=3",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t", "3", "-vf", video_filter,
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-b:v", "800k", "-g", str(max(1, int(fps * 2))),
            "-c:a", "aac", "-b:a", "128k", "-shortest", str(PAUSE_PATH),
        ],
        check=True,
        capture_output=True,
        timeout=90,
    )


def build_content_command(offset=0.0):
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-re"]
    if offset > 0:
        command += ["-ss", f"{offset:.3f}"]
    command += [
        "-stream_loop", "-1", "-i", str(VIDEO_PATH),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
        "-f", "flv", f"{RTMP_URL}/{STREAM_KEY}",
    ]
    return command


def build_pause_command():
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-re", "-stream_loop", "-1", "-i", str(PAUSE_PATH),
        "-c", "copy", "-f", "flv", f"{RTMP_URL}/{STREAM_KEY}",
    ]


async def stop_stream_process():
    global stream_process
    if stream_process and stream_process.returncode is None:
        stream_process.terminate()
        try:
            await asyncio.wait_for(stream_process.wait(), timeout=8)
        except asyncio.TimeoutError:
            stream_process.kill()
            await stream_process.wait()
    stream_process = None


async def start_ffmpeg(command):
    global stream_process
    stream_process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(4)
    if stream_process.returncode is not None:
        error = await stream_process.stderr.read()
        logger.error("FFmpeg exited: %s", error.decode(errors="replace")[-3000:])
        stream_process = None
        return False
    return True


async def start_content_stream(offset=0.0):
    return await start_ffmpeg(build_content_command(offset))


async def start_pause_stream():
    return await start_ffmpeg(build_pause_command())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    await update.message.reply_text(
        "🎬 YouTube Drive Live Bot\n\n"
        "Google Drive video link bhejo.\n\n"
        "/liveon - Start Live\n"
        "/pause - Show black pause screen\n"
        "/resume - Continue video\n"
        "/liveoff - Stop Live\n"
        "/delete - Delete Video"
    )


async def receive_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return

    url = update.message.text.strip()
    if not valid_drive_url(url):
        await update.message.reply_text("❌ Valid Google Drive link bhejo.")
        return

    if stream_process and stream_process.returncode is None:
        await update.message.reply_text("⚠️ Pehle /liveoff bhejo.")
        return

    await update.message.reply_text("⏳ Google Drive se video download ho rahi hai...")
    try:
        success = await asyncio.to_thread(download_drive_video, url)
        if success:
            size_mb = VIDEO_PATH.stat().st_size / (1024 * 1024)
            await update.message.reply_text(
                f"✅ Video downloaded successfully!\n\n📁 Size: {size_mb:.1f} MB\n\nAb /liveon bhejo."
            )
        else:
            await update.message.reply_text(
                "❌ Download failed.\n\n"
                "Check karo:\n"
                "1. Anyone with the link permission enabled ho.\n"
                "2. Google Drive link correct ho.\n"
                "3. Download quota exceed na hua ho."
            )
    except Exception:
        logger.exception("Google Drive download failed")
        await update.message.reply_text("❌ Download error. Render logs check karo.")


async def live_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_mode, video_duration, video_position, video_started_at
    if not is_owner(update.effective_user.id):
        return

    async with control_lock:
        if not VIDEO_PATH.exists():
            await update.message.reply_text("❌ Pehle Google Drive video link bhejo.")
            return
        if stream_process and stream_process.returncode is None:
            await update.message.reply_text("⚠️ Live already running.")
            return

        await update.message.reply_text("🔴 Starting YouTube Live...")
        try:
            video_duration, width, height, fps = await asyncio.to_thread(probe_video, VIDEO_PATH)
            if video_duration <= 0:
                raise RuntimeError("Video duration could not be detected")
            video_position = 0.0
            ok = await start_content_stream(0.0)
            if ok:
                stream_mode = "playing"
                video_started_at = time.monotonic()
                await update.message.reply_text("✅ YouTube Live Started!\n🔁 Video looping enabled.")
            else:
                stream_mode = "off"
                video_started_at = None
                await update.message.reply_text("❌ FFmpeg start failed. Render logs check karo.")
        except Exception:
            logger.exception("Could not start video stream")
            stream_mode = "off"
            video_started_at = None
            await update.message.reply_text("❌ Streaming start nahi hui. Render logs check karo.")


async def pause_live(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_mode, video_position, video_started_at
    if not is_owner(update.effective_user.id):
        return

    async with control_lock:
        if stream_mode == "paused":
            await update.message.reply_text("⏸ Stream already paused hai.")
            return
        if stream_mode != "playing" or not stream_process or stream_process.returncode is not None:
            await update.message.reply_text("⚠️ Abhi koi running live video nahi hai.")
            return

        elapsed = time.monotonic() - video_started_at if video_started_at else 0.0
        video_position = (video_position + elapsed) % video_duration

        try:
            _, width, height, fps = await asyncio.to_thread(probe_video, VIDEO_PATH)
            await asyncio.to_thread(create_pause_screen, width, height, fps)
        except Exception:
            logger.exception("Pause screen generation failed")
            await update.message.reply_text("❌ Pause screen nahi ban payi. Current live continue ho rahi hai.")
            return

        await stop_stream_process()
        if await start_pause_stream():
            stream_mode = "paused"
            video_started_at = None
            await update.message.reply_text(
                "⏸ Pause screen live hai.\nResume karne ke liye /resume bhejo.\n"
                "Note: YouTube RTMP reconnect ho sakta hai."
            )
        else:
            stream_mode = "off"
            video_started_at = None
            await update.message.reply_text("❌ Pause screen start nahi hui. Live stream ruk gayi ho sakti hai.")


async def resume_live(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_mode, video_position, video_started_at
    if not is_owner(update.effective_user.id):
        return

    async with control_lock:
        if stream_mode != "paused":
            await update.message.reply_text("⚠️ Stream pause nahi hai.")
            return

        await update.message.reply_text("▶️ Video resume ho rahi hai...")
        await stop_stream_process()
        try:
            ok = await start_content_stream(video_position)
            if ok:
                stream_mode = "playing"
                video_started_at = time.monotonic()
                await update.message.reply_text(
                    "▶️ Video resume ho gayi.\n"
                    "Note: Seek keyframe par hone ki wajah se position kuch seconds aage/peeche ho sakti hai."
                )
            else:
                stream_mode = "off"
                video_started_at = None
                await update.message.reply_text("❌ Video resume nahi hui. Render logs check karo.")
        except Exception:
            logger.exception("Resume failed")
            stream_mode = "off"
            video_started_at = None
            await update.message.reply_text("❌ Resume error. Render logs check karo.")


async def live_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_mode, video_started_at, video_position
    if not is_owner(update.effective_user.id):
        return

    async with control_lock:
        if stream_process and stream_process.returncode is None:
            await stop_stream_process()
            stream_mode = "off"
            video_started_at = None
            video_position = 0.0
            await update.message.reply_text("⏹ YouTube Live Stopped.")
        else:
            stream_mode = "off"
            await update.message.reply_text("⚠️ No live stream running.")


async def delete_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_mode, video_started_at, video_position
    if not is_owner(update.effective_user.id):
        return

    async with control_lock:
        if stream_process and stream_process.returncode is None:
            await stop_stream_process()
        stream_mode = "off"
        video_started_at = None
        video_position = 0.0

        deleted = False
        for path in (VIDEO_PATH, PAUSE_PATH):
            if path.exists():
                path.unlink()
                deleted = True
        await update.message.reply_text(
            "🗑 Video deleted successfully." if deleted else "No video found."
        )


# Register handlers
bot_app.add_handler(CommandHandler("start", start))
bot_app.add_handler(CommandHandler("liveon", live_on))
bot_app.add_handler(CommandHandler("pause", pause_live))
bot_app.add_handler(CommandHandler("resume", resume_live))
bot_app.add_handler(CommandHandler("liveoff", live_off))
bot_app.add_handler(CommandHandler("delete", delete_video))
bot_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_link))


@app.on_event("startup")
async def startup():
    await bot_app.initialize()
    await bot_app.start()
    render_url = os.environ.get("RENDER_EXTERNAL_URL")
    if render_url:
        await bot_app.bot.set_webhook(f"{render_url}/telegram")
    logger.info("Bot started successfully")


@app.on_event("shutdown")
async def shutdown():
    global stream_mode, video_started_at
    await stop_stream_process()
    stream_mode = "off"
    video_started_at = None
    await bot_app.stop()
    await bot_app.shutdown()


@app.post("/telegram")
async def telegram_webhook(request: Request):
    data = await request.json()
    update = Update.de_json(data, bot_app.bot)
    await bot_app.process_update(update)
    return {"ok": True}


@app.get("/")
async def health():
    return {
        "status": "Google Drive Bot Running",
        "streaming": stream_process is not None and stream_process.returncode is None,
        "mode": stream_mode,
    }
    
