import os
import asyncio
import logging
from pathlib import Path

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

VIDEO_PATH = Path("/tmp/filmflock_video.mp4")

# Application
app = FastAPI()

bot_app = Application.builder().token(BOT_TOKEN).build()

stream_process = None


def is_owner(user_id):
    return user_id == OWNER_ID


# START COMMAND
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_owner(update.effective_user.id):
        return

    await update.message.reply_text(
        "🎬 YouTube Live Bot Ready!\n\n"
        "Send a video to upload it.\n\n"
        "/liveon - Start Live\n"
        "/liveoff - Stop Live\n"
        "/delete - Delete Video"
    )


# RECEIVE VIDEO
async def receive_video(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not is_owner(update.effective_user.id):
        return

    video = update.message.video

    if video.file_size and video.file_size > 20 * 1024 * 1024:
        await update.message.reply_text(
            "❌ Video 20 MB se bada hai.\n"
            "Standard Telegram Bot API download limit."
        )
        return

    await update.message.reply_text("⏳ Downloading video...")

    try:
        telegram_file = await context.bot.get_file(video.file_id)

        await telegram_file.download_to_drive(
            custom_path=str(VIDEO_PATH)
        )

        await update.message.reply_text(
            "✅ Video uploaded successfully!\n\n"
            "Ab /liveon bhejkar live start karo."
        )

    except Exception:
        logger.exception("Video download failed")

        await update.message.reply_text(
            "❌ Video download failed."
        )


# LIVE ON COMMAND
async def live_on(update: Update, context: ContextTypes.DEFAULT_TYPE):

    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if not VIDEO_PATH.exists():
        await update.message.reply_text(
            "❌ Pehle bot ko video bhejo."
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

    rtmp_target = f"{RTMP_URL}/{STREAM_KEY}"

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",

        "-re",
        "-stream_loop", "-1",

        "-i", str(VIDEO_PATH),

        # No video re-encoding
        "-c:v", "copy",

        # Audio encoding
        "-c:a", "aac",
        "-b:a", "128k",

        "-f", "flv",
        rtmp_target
    ]

    try:

        stream_process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL
        )

        await asyncio.sleep(4)

        if stream_process.returncode is not None:

            await update.message.reply_text(
                "❌ FFmpeg start failed.\n"
                "Video codec compatibility check karni hogi."
            )

        else:

            await update.message.reply_text(
                "✅ YouTube Live Started!\n\n"
                "🎥 Video Loop Enabled."
            )

    except Exception:

        logger.exception("Streaming error")

        await update.message.reply_text(
            "❌ Streaming start failed."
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
    MessageHandler(filters.VIDEO, receive_video)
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

        logger.info("Telegram webhook configured")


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
        "status": "Bot is running",
        "streaming": (
            stream_process is not None
            and stream_process.returncode is None
        )
    }
