import os
import asyncio
import logging
from pathlib import Path

from fastapi import FastAPI, Request, HTTPException
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
RTMP_URL = os.environ["RTMP_URL"].rstrip("/")
STREAM_KEY = os.environ["STREAM_KEY"]

VIDEO_PATH = Path("/tmp/filmflock_video.mp4")

app = FastAPI()
bot_app = Application.builder().token(BOT_TOKEN).build()

stream_process = None


def is_owner(user_id):
    return user_id == OWNER_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return

    await update.message.reply_text(
        "🎬 YouTube Live Bot Ready!\n\n"
        "Send a video to upload it.\n"
        "/liveon - Start live\n"
        "/liveoff - Stop live\n"
        "/delete - Delete uploaded video"
    )


async def receive_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return

    video = update.message.video

    if video.file_size and video.file_size > 20 * 1024 * 1024:
        await update.message.reply_text(
            "❌ Video 20 MB se bada hai. Standard Telegram Bot API "
            "se isse download nahi kar sakte."
        )
        return

    await update.message.reply_text("⏳ Downloading video...")

    try:
        telegram_file = await context.bot.get_file(video.file_id)
        await telegram_file.download_to_drive(custom_path=str(VIDEO_PATH))

        await update.message.reply_text(
            "✅ Video uploaded successfully!\n"
            "Ab /liveon bhejkar live start kar sakte ho."
        )

    except Exception as error:
        logger.exception("Video download failed")
        await update.message.reply_text(f"❌ Download failed: {error}")


async def live_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if not VIDEO_PATH.exists():
        await update.message.reply_text("❌ Pehle bot ko video bhejo.")
        return

    if stream_process and stream_process.returncode is None:
        await update.message.reply_text("⚠️ Live already running.")
        return

    await update.message.reply_text("🔴 Starting YouTube Live...")

    rtmp_target = f"{RTMP_URL}/{STREAM_KEY}"

    command = [
        "ffmpeg",
        "-re",
        "-stream_loop", "-1",
        "-i", str(VIDEO_PATH),
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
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

        await asyncio.sleep(3)

        if stream_process.returncode is not None:
            await update.message.reply_text(
                "❌ FFmpeg start nahi hua. RTMP settings check karni hongi."
            )
        else:
            await update.message.reply_text(
                "✅ YouTube Live streaming started!"
            )

    except Exception:
        logger.exception("Streaming failed")
        await update.message.reply_text("❌ Streaming start failed.")


async def live_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global stream_process

    if not is_owner(update.effective_user.id):
        return

    if stream_process and stream_process.returncode is None:
        stream_process.terminate()
        await stream_process.wait()
        stream_process = None
        await update.message.reply_text("⏹ Live stopped.")
    else:
        await update.message.reply_text("⚠️ No live stream is running.")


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
        await update.message.reply_text("🗑 Video deleted.")
    else:
        await update.message.reply_text("No video found.")


bot_app.add_handler(CommandHandler("start", start))
bot_app.add_handler(CommandHandler("liveon", live_on))
bot_app.add_handler(CommandHandler("liveoff", live_off))
bot_app.add_handler(CommandHandler("delete", delete_video))
bot_app.add_handler(MessageHandler(filters.VIDEO, receive_video))


@app.on_event("startup")
async def startup():
    await bot_app.initialize()
    await bot_app.start()

    render_url = os.environ.get("RENDER_EXTERNAL_URL")

    if render_url:
        await bot_app.bot.set_webhook(f"{render_url}/telegram")
        logger.info("Telegram webhook configured")


@app.on_event("shutdown")
async def shutdown():
    global stream_process

    if stream_process and stream_process.returncode is None:
        stream_process.terminate()
        await stream_process.wait()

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
    return {"status": "Bot is running"}
