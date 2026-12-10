"""
Mashrabov bot — linkdan video yoki MP3 yuklab beruvchi Telegram bot.

Ikki rejimda ishlaydi:
  * Render (yoki boshqa server) da: WEBHOOK rejimi — tekin 24/7.
  * O'z kompyuteringizda: POLLING rejimi (WEBHOOK_BASE / RENDER_EXTERNAL_URL bo'lmasa).
"""

import asyncio
import logging
import os
import re
import secrets
import shutil
import tempfile
import uuid
from pathlib import Path

import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

# ------------------------- Sozlamalar -------------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# Render RENDER_EXTERNAL_URL ni o'zi beradi (masalan https://mashrabov-bot.onrender.com)
BASE_URL = (os.getenv("WEBHOOK_BASE") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = "/webhook"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET") or secrets.token_hex(16)

MAX_BYTES = 49 * 1024 * 1024          # Telegram bot API cheklovi: 50 MB
MAX_PARALLEL = 2                       # Tekin server (512 MB RAM) uchun
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# Ixtiyoriy: YouTube "bot emasligingizni tasdiqlang" desa, cookies.txt matnini
# Render'da YT_COOKIES o'zgaruvchisiga qo'yasiz.
COOKIE_FILE = None
if os.getenv("YT_COOKIES"):
    COOKIE_FILE = os.path.join(tempfile.gettempdir(), "yt_cookies.txt")
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(os.getenv("YT_COOKIES"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mashrabov")

router = Router()
links: dict[str, str] = {}             # qisqa id -> link (callback_data 64 baytdan oshmasligi uchun)
semaphore = asyncio.Semaphore(MAX_PARALLEL)


# ------------------------- Yuklab olish -------------------------
def download(url: str, mode: str, workdir: str):
    opts = {
        "outtmpl": f"{workdir}/%(title).80s.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": MAX_BYTES,
        "restrictfilenames": False,
    }
    if mode == "mp3":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    else:
        # Tayyor (birlashtirilgan) mp4 — tez va kam RAM
        opts["format"] = (
            "best[ext=mp4][filesize<?49M]/best[filesize<?49M]/"
            "bv*[height<=480]+ba/b[height<=480]/best"
        )
        opts["merge_output_format"] = "mp4"
    if COOKIE_FILE:
        opts["cookiefile"] = COOKIE_FILE

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    files = [p for p in Path(workdir).iterdir() if p.is_file()]
    if not files:
        raise ValueError("too_big")
    file = max(files, key=lambda p: p.stat().st_size)
    if file.stat().st_size > MAX_BYTES:
        raise ValueError("too_big")
    return file, (info or {}).get("title") or "Fayl", (info or {}).get("duration")


# ------------------------- Handlerlar -------------------------
@router.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        f"Assalomu alaykum, <b>{message.from_user.first_name}</b>! 👋\n\n"
        "Men <b>Mashrabov</b> botman. Menga YouTube, Instagram, TikTok, "
        "Facebook va boshqa saytlardan link yuboring — <b>video</b> yoki "
        "<b>MP3</b> qilib beraman. 🎵🎬"
    )


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "ℹ️ <b>Qanday ishlatiladi:</b>\n"
        "1. Video linkini yuboring\n"
        "2. 🎬 Video yoki 🎵 MP3 tugmasini bosing\n"
        "3. Biroz kuting — fayl keladi\n\n"
        "⚠️ Telegram cheklovi sabab fayl 50 MB dan oshmasligi kerak."
    )


@router.message(F.text.regexp(URL_RE))
async def got_link(message: Message):
    url = URL_RE.search(message.text).group(0)
    key = uuid.uuid4().hex[:10]
    links[key] = url
    if len(links) > 500:                       # xotira to'lib ketmasin
        for old in list(links)[:250]:
            links.pop(old, None)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎬 Video", callback_data=f"dl:video:{key}"),
        InlineKeyboardButton(text="🎵 MP3", callback_data=f"dl:mp3:{key}"),
    ]])
    await message.reply("Qaysi formatda yuboray?", reply_markup=kb)


@router.callback_query(F.data.startswith("dl:"))
async def do_download(call: CallbackQuery):
    _, mode, key = call.data.split(":", 2)
    url = links.get(key)
    if not url:
        await call.answer("Link eskirgan, qaytadan yuboring.", show_alert=True)
        return
    await call.answer()
    status = await call.message.edit_text("⏳ Yuklanmoqda, biroz kuting...")

    workdir = tempfile.mkdtemp(prefix="dl_")
    try:
        async with semaphore:
            file, title, duration = await asyncio.to_thread(download, url, mode, workdir)
        await status.edit_text("📤 Yuborilmoqda...")
        caption = f"{title}\n\n🤖 @{(await call.bot.me()).username}"
        if mode == "mp3":
            await call.message.answer_audio(
                FSInputFile(file), title=title[:60], caption=caption[:1000],
                duration=int(duration) if duration else None,
            )
        else:
            await call.message.answer_video(
                FSInputFile(file), caption=caption[:1000], supports_streaming=True,
            )
        await status.delete()
    except ValueError:
        await status.edit_text("❌ Fayl 50 MB dan katta. Qisqaroq video yoki MP3 ni tanlang.")
    except yt_dlp.utils.DownloadError as e:
        log.warning("DownloadError: %s", e)
        await status.edit_text(
            "❌ Yuklab bo'lmadi. Link to'g'riligini tekshiring yoki birozdan keyin urinib ko'ring."
        )
    except Exception:
        log.exception("Kutilmagan xato")
        await status.edit_text("❌ Xatolik yuz berdi. Keyinroq urinib ko'ring.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.message()
async def other(message: Message):
    await message.answer("Menga video linkini yuboring 🙂  (/help)")


# ------------------------- Ishga tushirish -------------------------
async def on_startup(bot: Bot, dispatcher: Dispatcher):
    await bot.set_webhook(
        f"{BASE_URL}{WEBHOOK_PATH}",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=dispatcher.resolve_used_update_types(),
    )
    log.info("Webhook o'rnatildi: %s%s", BASE_URL, WEBHOOK_PATH)


async def health(_request):
    return web.Response(text="Mashrabov bot ishlayapti ✅")


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN o'zgaruvchisi berilmagan!")

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if BASE_URL:
        # Server rejimi (Render) — webhook
        dp.startup.register(on_startup)
        app = web.Application()
        app.router.add_get("/", health)
        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=WEBHOOK_SECRET).register(
            app, path=WEBHOOK_PATH
        )
        setup_application(app, dp, bot=bot)
        web.run_app(app, host="0.0.0.0", port=PORT)
    else:
        # Kompyuterda sinash — polling
        async def run():
            await bot.delete_webhook(drop_pending_updates=False)
            log.info("Polling rejimida ishga tushdi")
            await dp.start_polling(bot)
        asyncio.run(run())


if __name__ == "__main__":
    main()
