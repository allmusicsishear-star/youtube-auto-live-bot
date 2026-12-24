import os
import asyncio
import logging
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
    filters
)

# Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Environment Variables
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
RTMP_URL = os.environ["RTMP_URL"].rstrip("/")
STREAM_KEY = os.environ["STREAM_KEY"]

VIDEO_PATH = Path("/tmp/drive_video.mp4")

# Application
app = FastAPI()
bot_app = Application.builder().token(BOT_TOKEN).build()

stream_process = None


def is_owner(user_id):
    return user_id == OWNER_ID


# Google Drive URL validation
def valid_drive_url(url):
    try:
        parsed = urlparse(url)

        return (
            parsed.scheme == "https"
            and parsed.hostname in [
                "drive.google.com",
                "docs.google.com"
            ]
        )

    except Exception:
        return False


# Download video
def download_drive_video(url):

    if VIDEO_PATH.exists():
        VIDEO_PATH.unlink()

    result = gdown.download(
        url=url,
        output=str(VIDEO_PATH),
        quiet=True
    )

    if (
        result is not None
        and VIDEO_PATH.exists()
        and VIDEO_PATH.stat().st_size > 0
    ):
        return True

    if VIDEO_PATH.exists():
        VIDEO_PATH.unlink()

    return False


# START COMMAND
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_owner(update.effective_user.id):
        return

    await update.message.reply_text(
        "🎬 YouTube Drive Live Bot\n\n"
        "Google Drive video link bhejo.\n\n"
        "/liveon - Start Live\n"
        "/liveoff - Stop Live\n"
        "/delete - Delete Video"
    )


# RECEIVE GOOGLE DRIVE LINK
async def receive_link(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_owner(update.effective_user.id):
        return

    global stream_process

    url = update.message.text.strip()

    if not valid_drive_url(url):
        await update.message.reply_text(
            "❌ Valid Google Drive link bhejo."
        )
        return

    if stream_process and stream_process.returncode is None:
        await update.message.reply_text(
            "⚠️ Pehle /liveoff bhejo."
        )
        return

    await update.message.reply_text(
        "⏳ Google Drive se video download ho rahi hai..."
    )

    try:

        success = await asyncio.to_thread(
            download_drive_video,
            url
        )

        if success:

            size_mb = VIDEO_PATH.stat().st_size / (1024 * 1024)

            await update.message.reply_text(
                f"✅ Video downloaded successfully!\n\n"
                f"📁 Size: {size_mb:.1f} MB\n\n"
                f"Ab /liveon bhejo."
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

        await update.message.reply_text(
            "❌ Download error. Render logs check karo."
        )


# LIVE ON COMMAND
async def live_on(update: Update, context: ContextTypes.DEFAULT_TYPE):

    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if not VIDEO_PATH.exists():

        await update.message.reply_text(
            "❌ Pehle Google Drive video link bhejo."
        )
        return

    if stream_process and stream_process.returncode is None:

        await update.message.reply_text(
            "⚠️ Live already running."
        )
        return

    await update.message.reply_text(
        "🔴 Starting YouTube Live..."
    )

    # FFmpeg command
    # Original video bitrate preserved

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",

        "-re",
        "-stream_loop", "-1",
        "-i", str(VIDEO_PATH),

        "-c:v", "copy",

        "-c:a", "aac",
        "-b:a", "128k",

        "-f", "flv",
        f"{RTMP_URL}/{STREAM_KEY}"
    ]

    try:

        stream_process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL
        )

        await asyncio.sleep(4)

        if stream_process.returncode is not None:

            stream_process = None

            await update.message.reply_text(
                "❌ FFmpeg start failed. Video codec check karo."
            )

        else:

            await update.message.reply_text(
                "✅ YouTube Live Started!\n"
                "🔁 Video looping enabled."
            )

    except Exception:

        logger.exception("FFmpeg error")
        stream_process = None

        await update.message.reply_text(
            "❌ Streaming failed."
        )


# LIVE OFF COMMAND
async def live_off(update: Update, context: ContextTypes.DEFAULT_TYPE):

    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if stream_process and stream_process.returncode is None:

        stream_process.terminate()
        await stream_process.wait()

        stream_process = None

        await update.message.reply_text(
            "⏹ YouTube Live Stopped."
        )

    else:

        await update.message.reply_text(
            "⚠️ No live stream running."
        )


# DELETE VIDEO COMMAND
async def delete_video(update: Update, context: ContextTypes.DEFAULT_TYPE):

    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if stream_process and stream_process.returncode is None:

        stream_process.terminate()
        await stream_process.wait()

        stream_process = None

    if VIDEO_PATH.exists():

        VIDEO_PATH.unlink()

        await update.message.reply_text(
            "🗑 Video deleted successfully."
        )

    else:

        await update.message.reply_text(
            "No video found."
        )


# REGISTER HANDLERS
bot_app.add_handler(CommandHandler("start", start))
bot_app.add_handler(CommandHandler("liveon", live_on))
bot_app.add_handler(CommandHandler("liveoff", live_off))
bot_app.add_handler(CommandHandler("delete", delete_video))

bot_app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        receive_link
    )
)


# STARTUP
@app.on_event("startup")
async def startup():

    await bot_app.initialize()
    await bot_app.start()

    render_url = os.environ.get("RENDER_EXTERNAL_URL")

    if render_url:

        await bot_app.bot.set_webhook(
            f"{render_url}/telegram"
        )

    logger.info("Bot started successfully")


# SHUTDOWN
@app.on_event("shutdown")
async def shutdown():

    global stream_process

    if stream_process and stream_process.returncode is None:

        stream_process.terminate()
        await stream_process.wait()

    await bot_app.stop()
    await bot_app.shutdown()


# TELEGRAM WEBHOOK
@app.post("/telegram")
async def telegram_webhook(request: Request):

    data = await request.json()

    update = Update.de_json(
        data,
        bot_app.bot
    )

    await bot_app.process_update(update)

    return {"ok": True}


# HEALTH CHECK
@app.get("/")
async def health():

    return {
        "status": "Google Drive Bot Running",
        "streaming": (
            stream_process is not None
            and stream_process.returncode is None
        )
    }
