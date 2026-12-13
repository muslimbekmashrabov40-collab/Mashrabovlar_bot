"""
Mashrabov bot — musiqa, video va rasm yuklovchi Telegram bot.

  🆕 Yangi musiqalar · 🔥 Top musiqalar · 🔎 Qo'shiq qidirish · 🎤 Musiqa aniqlash
  🎬 Video (YouTube, Instagram, TikTok, Facebook, X, Pinterest ...) · 🖼 Rasm / albom · 🎵 MP3
  📦 50 MB dan katta fayllar (2 GB gacha) — TG_API_ID va TG_API_HASH berilsa
  🌐 Til: O'zbek / Русский / English

Render (server) da WEBHOOK rejimida, kompyuterda POLLING rejimida ishlaydi.
"""

import asyncio
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from html import escape
from pathlib import Path

import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

# ======================= Sozlamalar =======================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BASE_URL = (os.getenv("WEBHOOK_BASE") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = "/webhook"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET") or secrets.token_hex(16)

PART_LIMIT = 48 * 1024 * 1024        # oddiy bot orqali yuborish chegarasi (50 MB dan kichik)
PHOTO_LIMIT = 10 * 1024 * 1024
TG_API_ID = os.getenv("TG_API_ID", "").strip()
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
BIG_MODE = bool(TG_API_ID and TG_API_HASH)               # 2 GB gacha yuborish yoqilganmi
SPLIT_MAX = 400 * 1024 * 1024                            # qismlarga bo'lib yuborish chegarasi
BIG_LIMIT = 1900 * 1024 * 1024                           # bitta fayl uchun Telegram chegarasi (2 GB dan kichik)
MAX_TOTAL = (3200 if BIG_MODE else 400) * 1024 * 1024    # bitta yuklash uchun eng katta hajm
MAX_PARALLEL = 2
PAGE_SIZE = 8
SEARCH_COUNT = 24
VOICE_LIMIT = 20 * 1024 * 1024                           # Telegram bot yuklab olish chegarasi

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
YT_ID_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/))([\w-]{11})"
)
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp"}
NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]

# Ixtiyoriy cookies (Render -> Environment): YT_COOKIES (YouTube), IG_COOKIES (Instagram)
COOKIE_FILE = None
_cookie_text = "\n".join(filter(None, [os.getenv("YT_COOKIES"), os.getenv("IG_COOKIES")]))
if _cookie_text.strip():
    COOKIE_FILE = os.path.join(tempfile.gettempdir(), "cookies.txt")
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        if not _cookie_text.lstrip().startswith("# Netscape"):
            f.write("# Netscape HTTP Cookie File\n")
        f.write(_cookie_text)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mashrabov")

router = Router()
semaphore = asyncio.Semaphore(MAX_PARALLEL)
links: dict[str, str] = {}
searches: dict[str, dict] = {}
langs: dict[int, str] = {}
tclient = None                                           # Telethon (MTProto) — katta fayllar uchun


last_errors: list[str] = []
# YouTube'ga kirishning turli usullari (biri bloklansa, keyingisi sinaladi)
YT_CLIENTS = [None, ["android_vr"], ["tv"], ["ios"], ["mweb"], ["web_embedded"]]


def note_err(where: str, e: Exception):
    t = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("\n", " ")
    last_errors.append(f"{where}: {t[:160]}")
    del last_errors[:-8]


class TooBig(Exception):
    pass


class NothingFound(Exception):
    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


# ======================= Tillar =======================
TEXTS = {
    "uz": {
        "btn_new": "🆕 Yangi musiqalar", "btn_top": "🔥 Top musiqalar",
        "btn_search": "🔎 Qo'shiq qidirish", "btn_shazam": "🎤 Musiqa aniqlash",
        "btn_video": "🎬 Video yuklash", "btn_photo": "🖼 Rasm yuklash",
        "btn_help": "ℹ️ Yordam", "btn_lang": "🌐 Til",
        "placeholder": "Qo'shiq nomi yoki link yuboring...",
        "welcome": (
            "✨ <b>Mashrabov Bot</b> ✨\n\n"
            "🔵 <b>Musiqa</b>\n"
            "🆕 Yangi va 🔥 top qo'shiqlar, 🔎 nom bo'yicha qidiruv,\n"
            "🎤 ovoz, audio yoki videodan qo'shiqni aniqlash.\n\n"
            "🟢 <b>Video va rasm yuklash</b>\n"
            "📸 Instagram · 🎵 TikTok · ▶️ YouTube · 📘 Facebook · 𝕏 · 📌 Pinterest\n"
            "⚡ Linkni yuboring: video, rasm yoki albomni yuklab beraman.\n\n"
            "🟣 <b>Qo'shimcha</b>\n"
            "🎵 Videodan MP3 · 🖼 YouTube muqovasi · 📦 katta fayllar\n\n"
            "👇 Menyudan tanlang yoki qo'shiq nomini yozing."),
        "help": (
            "ℹ️ <b>Qanday ishlatiladi</b>\n\n"
            "🔎 <b>Qo'shiq topish:</b> qo'shiq yoki ijrochi nomini yozing, ro'yxatdan raqamni bosing.\n"
            "🆕🔥 <b>Yangi / Top:</b> menyudagi tugmalarni bosing.\n"
            "🎤 <b>Musiqa aniqlash:</b> ovozli xabar, audio yoki video yuboring.\n"
            "🎬 <b>Video / 🖼 Rasm / 🎵 MP3:</b> linkni yuboring va tugmani bosing.\n"
            "📦 Katta fayllar ham yuboriladi (hajmi {mb} MB gacha).\n\n"
            "⏳ Bot ishlatilmasa uxlaydi — birinchi javob 1 daqiqagacha kechikishi mumkin."),
        "ask_search": "🔎 Qo'shiq yoki ijrochi nomini yozing:\n<i>Masalan: Shohjahon Jo'rayev Zebo</i>",
        "ask_video": "🎬 Video linkini yuboring (YouTube, Instagram, TikTok, Facebook, X, Pinterest).",
        "ask_photo": ("🖼 Instagram post / Pinterest / X linkini yuboring — rasm yoki albomni yuklab beraman.\n"
                      "YouTube linki bo'lsa — video muqovasini beraman."),
        "ask_shazam": "🎤 Ovozli xabar, audio yoki video yuboring — qo'shiq nomini aniqlayman.",
        "searching": "🔎 «{q}» qidirilmoqda...", "loading_list": "⏳ Ro'yxat tayyorlanmoqda...",
        "results": "🎵 <b>Kerakli qo'shiqni tanlang:</b>\n", "no_results": "😕 Hech narsa topilmadi. Boshqacha yozib ko'ring.",
        "title_new": "🆕 <b>Yangi musiqalar</b>\n", "title_top": "🔥 <b>Top musiqalar</b>\n",
        "downloading": "⏳ Yuklanmoqda: <b>{t}</b>", "loading": "⏳ Yuklanmoqda, biroz kuting...",
        "sending": "📤 Yuborilmoqda...", "sending_n": "📤 Yuborilmoqda... ({n} ta fayl)",
        "song_fail": "😕 Bu qo'shiq hozir topilmadi. Ro'yxatdan boshqasini tanlang.",
        "dl_fail": "😕 Yuklab bo'lmadi. Linkni tekshiring yoki boshqa linkni sinab ko'ring.",
        "err": "❌ Xatolik yuz berdi. Keyinroq urinib ko'ring.",
        "too_big": "❌ Fayl {mb} MB dan katta, yuklab bo'lmadi. MP3 ni tanlab ko'ring.",
        "no_media": "❌ Bu linkdan rasm yoki video topilmadi. Post yopiq (private) bo'lishi mumkin.",
        "what": "Nimani yuklab beray?", "expired": "Eskirgan, qaytadan yuboring.",
        "lang_choose": "🌐 Tilni tanlang:", "lang_set": "✅ Til o'zgartirildi.",
        "sh_work": "🎧 Eshitilmoqda...", "sh_fail": "😕 Qo'shiq aniqlanmadi. Ovoz aniqroq / uzunroq (10–20 soniya) bo'lsin.",
        "sh_na": "😕 Musiqa aniqlash hozir ishlamayapti. Keyinroq urinib ko'ring.",
        "sh_big": "❌ Fayl juda katta (20 MB dan kichik bo'lsin).",
        "sh_found": "🎶 <b>{a}</b> — {t}\n\nQuyidagidan tanlang:", "part": "📦 Qism {i}/{n}",
        "close": "❌ Yopish", "photo_btn": "🖼 Rasm / albom", "cover_btn": "🖼 Muqova",
    },
    "ru": {
        "btn_new": "🆕 Новинки", "btn_top": "🔥 Топ музыка",
        "btn_search": "🔎 Поиск песни", "btn_shazam": "🎤 Распознать музыку",
        "btn_video": "🎬 Скачать видео", "btn_photo": "🖼 Скачать фото",
        "btn_help": "ℹ️ Помощь", "btn_lang": "🌐 Язык",
        "placeholder": "Название песни или ссылка...",
        "welcome": (
            "✨ <b>Mashrabov Bot</b> ✨\n\n"
            "🔵 <b>Музыка</b>\n"
            "🆕 Новинки и 🔥 топ, 🔎 поиск по названию,\n"
            "🎤 распознавание песни по голосу, аудио или видео.\n\n"
            "🟢 <b>Видео и фото</b>\n"
            "📸 Instagram · 🎵 TikTok · ▶️ YouTube · 📘 Facebook · 𝕏 · 📌 Pinterest\n"
            "⚡ Отправьте ссылку — скачаю видео, фото или альбом.\n\n"
            "🟣 <b>Дополнительно</b>\n"
            "🎵 MP3 из видео · 🖼 обложка YouTube · 📦 большие файлы\n\n"
            "👇 Выберите в меню или напишите название песни."),
        "help": (
            "ℹ️ <b>Как пользоваться</b>\n\n"
            "🔎 <b>Поиск:</b> напишите название песни или исполнителя и нажмите номер.\n"
            "🆕🔥 <b>Новинки / Топ:</b> кнопки в меню.\n"
            "🎤 <b>Распознавание:</b> отправьте голосовое, аудио или видео.\n"
            "🎬 <b>Видео / 🖼 Фото / 🎵 MP3:</b> отправьте ссылку и нажмите кнопку.\n"
            "📦 Большие файлы тоже отправляются (до {mb} МБ).\n\n"
            "⏳ Если бот долго не использовался, первый ответ может занять до минуты."),
        "ask_search": "🔎 Напишите название песни или исполнителя:",
        "ask_video": "🎬 Отправьте ссылку на видео (YouTube, Instagram, TikTok, Facebook, X, Pinterest).",
        "ask_photo": "🖼 Отправьте ссылку на пост Instagram / Pinterest / X — скачаю фото или альбом.",
        "ask_shazam": "🎤 Отправьте голосовое, аудио или видео — я определю песню.",
        "searching": "🔎 Ищу «{q}»...", "loading_list": "⏳ Готовлю список...",
        "results": "🎵 <b>Выберите песню:</b>\n", "no_results": "😕 Ничего не найдено. Попробуйте иначе.",
        "title_new": "🆕 <b>Новинки</b>\n", "title_top": "🔥 <b>Топ музыка</b>\n",
        "downloading": "⏳ Загрузка: <b>{t}</b>", "loading": "⏳ Загрузка, подождите...",
        "sending": "📤 Отправляю...", "sending_n": "📤 Отправляю... ({n} файлов)",
        "song_fail": "😕 Эту песню сейчас не удалось найти. Выберите другую из списка.",
        "dl_fail": "😕 Не удалось скачать. Проверьте ссылку или попробуйте другую.",
        "err": "❌ Произошла ошибка. Попробуйте позже.",
        "too_big": "❌ Файл больше {mb} МБ, скачать нельзя. Попробуйте MP3.",
        "no_media": "❌ По ссылке нет фото или видео. Возможно, пост закрытый.",
        "what": "Что скачать?", "expired": "Устарело, отправьте заново.",
        "lang_choose": "🌐 Выберите язык:", "lang_set": "✅ Язык изменён.",
        "sh_work": "🎧 Слушаю...", "sh_fail": "😕 Песня не распознана. Нужен чёткий звук 10–20 секунд.",
        "sh_na": "😕 Распознавание сейчас недоступно. Попробуйте позже.",
        "sh_big": "❌ Файл слишком большой (до 20 МБ).",
        "sh_found": "🎶 <b>{a}</b> — {t}\n\nВыберите:", "part": "📦 Часть {i}/{n}",
        "close": "❌ Закрыть", "photo_btn": "🖼 Фото / альбом", "cover_btn": "🖼 Обложка",
    },
    "en": {
        "btn_new": "🆕 New music", "btn_top": "🔥 Top music",
        "btn_search": "🔎 Search song", "btn_shazam": "🎤 Recognize music",
        "btn_video": "🎬 Download video", "btn_photo": "🖼 Download photo",
        "btn_help": "ℹ️ Help", "btn_lang": "🌐 Language",
        "placeholder": "Song name or link...",
        "welcome": (
            "✨ <b>Mashrabov Bot</b> ✨\n\n"
            "🔵 <b>Music</b>\n"
            "🆕 New and 🔥 top songs, 🔎 search by name,\n"
            "🎤 recognize a song from voice, audio or video.\n\n"
            "🟢 <b>Video and photos</b>\n"
            "📸 Instagram · 🎵 TikTok · ▶️ YouTube · 📘 Facebook · 𝕏 · 📌 Pinterest\n"
            "⚡ Send a link — I'll download the video, photo or album.\n\n"
            "🟣 <b>Extras</b>\n"
            "🎵 MP3 from video · 🖼 YouTube cover · 📦 large files\n\n"
            "👇 Pick from the menu or type a song name."),
        "help": (
            "ℹ️ <b>How to use</b>\n\n"
            "🔎 <b>Search:</b> type a song or artist name and tap a number.\n"
            "🆕🔥 <b>New / Top:</b> menu buttons.\n"
            "🎤 <b>Recognize:</b> send a voice message, audio or video.\n"
            "🎬 <b>Video / 🖼 Photo / 🎵 MP3:</b> send a link and tap a button.\n"
            "📦 Large files are supported (up to {mb} MB).\n\n"
            "⏳ If the bot was idle, the first reply may take up to a minute."),
        "ask_search": "🔎 Type a song or artist name:",
        "ask_video": "🎬 Send a video link (YouTube, Instagram, TikTok, Facebook, X, Pinterest).",
        "ask_photo": "🖼 Send an Instagram / Pinterest / X post link — I'll download the photo or album.",
        "ask_shazam": "🎤 Send a voice message, audio or video — I'll identify the song.",
        "searching": "🔎 Searching «{q}»...", "loading_list": "⏳ Preparing the list...",
        "results": "🎵 <b>Choose a song:</b>\n", "no_results": "😕 Nothing found. Try different words.",
        "title_new": "🆕 <b>New music</b>\n", "title_top": "🔥 <b>Top music</b>\n",
        "downloading": "⏳ Downloading: <b>{t}</b>", "loading": "⏳ Downloading, please wait...",
        "sending": "📤 Sending...", "sending_n": "📤 Sending... ({n} files)",
        "song_fail": "😕 Couldn't get this song right now. Pick another one from the list.",
        "dl_fail": "😕 Download failed. Check the link or try another one.",
        "err": "❌ Something went wrong. Try again later.",
        "too_big": "❌ File is larger than {mb} MB. Try MP3.",
        "no_media": "❌ No photo or video found at this link. The post may be private.",
        "what": "What should I download?", "expired": "Expired, please send again.",
        "lang_choose": "🌐 Choose a language:", "lang_set": "✅ Language changed.",
        "sh_work": "🎧 Listening...", "sh_fail": "😕 Couldn't recognize. Send a clear 10–20 second clip.",
        "sh_na": "😕 Recognition is unavailable right now. Try later.",
        "sh_big": "❌ File too large (max 20 MB).",
        "sh_found": "🎶 <b>{a}</b> — {t}\n\nChoose:", "part": "📦 Part {i}/{n}",
        "close": "❌ Close", "photo_btn": "🖼 Photo / album", "cover_btn": "🖼 Cover",
    },
}
LANG_NAMES = {"uz": "🇺🇿 O'zbek", "ru": "🇷🇺 Русский", "en": "🇺🇸 English"}
MENU_ACTIONS = {}                                         # tugma matni -> amal
for _l, _d in TEXTS.items():
    for _k in ("new", "top", "search", "shazam", "video", "photo", "help", "lang"):
        MENU_ACTIONS[_d[f"btn_{_k}"]] = _k


def lang_of(uid: int) -> str:
    return langs.get(uid, "uz")


def tr(uid: int, key: str, **kw) -> str:
    s = TEXTS[lang_of(uid)][key]
    kw.setdefault("mb", MAX_TOTAL // (1024 * 1024))
    return s.format(**kw) if kw else s


def menu_kb(uid: int) -> ReplyKeyboardMarkup:
    t = TEXTS[lang_of(uid)]
    k = lambda key: KeyboardButton(text=t[key])  # noqa: E731
    return ReplyKeyboardMarkup(
        keyboard=[
            [k("btn_new"), k("btn_top")],
            [k("btn_search"), k("btn_shazam")],
            [k("btn_video"), k("btn_photo")],
            [k("btn_help"), k("btn_lang")],
        ],
        resize_keyboard=True, input_field_placeholder=t["placeholder"])


# ======================= Yordamchilar =======================
def short_err(e: Exception) -> str:
    t = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    return re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*\S+:\s*)?", "", t.strip())[:230]


def remember(store: dict, value) -> str:
    key = uuid.uuid4().hex[:10]
    store[key] = value
    if len(store) > 1000:
        for old in list(store)[:500]:
            store.pop(old, None)
    return key


def fmt_dur(sec) -> str:
    if not sec:
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def clean_title(title: str) -> str:
    t = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", title)
    t = re.sub(r"(?i)\b(official|music|video|audio|clip|klip|lyrics?|hd|4k|mv|premyera|premiere)\b", " ", t)
    t = re.sub(r"#\S+|[|/\\_\-–—:]+", " ", t)
    return re.sub(r"\s+", " ", t).strip() or title


# ======================= Yuklab olish (sinxron, alohida oqimda) =======================
def ydl_opts(workdir: str) -> dict:
    o = {
        "outtmpl": f"{workdir}/%(title).60B [%(id)s].%(ext)s",
        "noplaylist": True, "quiet": True, "no_warnings": True,
        "max_filesize": MAX_TOTAL, "socket_timeout": 30, "retries": 3,
        "concurrent_fragment_downloads": 4,
    }
    if COOKIE_FILE:
        o["cookiefile"] = COOKIE_FILE
    return o


def list_files(workdir: str) -> list[Path]:
    return sorted(
        (p for p in Path(workdir).rglob("*") if p.is_file() and not p.name.endswith((".part", ".json", ".ytdl"))),
        key=lambda p: p.name)


def yt_extract(url: str, opts: dict, download: bool = True) -> dict:
    """YouTube uchun bir necha 'klient' usulini birma-bir sinab ko'radi."""
    sets = YT_CLIENTS if re.search(r"youtu", url) else [None]
    last = None
    for cs in sets:
        o = dict(opts)
        if cs:
            o["extractor_args"] = {"youtube": {"player_client": cs}}
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                return ydl.extract_info(url, download=download) or {}
        except yt_dlp.utils.DownloadError as e:
            last = e
            note_err(f"{'/'.join(cs) if cs else 'default'}", e)
            log.warning("yt-dlp [%s] bo'lmadi: %s", cs or "default", short_err(e))
    raise last


def ytdlp_video(url: str, workdir: str, height: int = 720) -> tuple[Path, str]:
    opts = ydl_opts(workdir)
    opts["format"] = (f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/b[height<={height}][ext=mp4]/"
                      f"bv*[height<={height}]+ba/b[height<={height}]/b")
    opts["merge_output_format"] = "mp4"
    info = yt_extract(url, opts)
    files = [p for p in list_files(workdir) if p.suffix.lower() in VIDEO_EXT]
    if not files:
        raise TooBig()
    return max(files, key=lambda p: p.stat().st_size), info.get("title") or "Video"


def ytdlp_audio(url: str, workdir: str) -> tuple[Path, str, str, int | None]:
    opts = ydl_opts(workdir)
    opts["format"] = "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best"
    info = yt_extract(url, opts)
    if "entries" in info:
        info = next((e for e in info["entries"] if e), {}) or {}
    files = list_files(workdir)
    if not files:
        raise NothingFound()
    src = max(files, key=lambda p: p.stat().st_size)
    if src.suffix.lower() not in (".m4a", ".mp3"):
        out = src.with_suffix(".mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn",
                        "-c:a", "libmp3lame", "-b:a", "128k", str(out)], check=True, timeout=1800)
        src.unlink(missing_ok=True)
        src = out
    title = info.get("track") or info.get("title") or "Audio"
    artist = info.get("artist") or info.get("uploader") or info.get("channel") or ""
    return src, title, artist, info.get("duration")


def audio_with_fallback(url: str, title: str, workdir: str):
    """Avval asl manbadan, bo'lmasa SoundCloud'dan yuklaydi."""
    first_err = ""
    try:
        return ytdlp_audio(url, workdir)
    except (yt_dlp.utils.DownloadError, NothingFound) as e:
        if "soundcloud" in url:
            raise
        first_err = short_err(e)
        log.warning("Asl manbadan bo'lmadi (%s): %s", url, first_err)
    shutil.rmtree(workdir, ignore_errors=True)
    os.makedirs(workdir, exist_ok=True)
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"scsearch5:{clean_title(title)}", download=False) or {}
    for e in info.get("entries") or []:
        sc_url = e and (e.get("url") or e.get("webpage_url"))
        if not sc_url:
            continue
        try:
            return ytdlp_audio(sc_url, workdir)
        except Exception as err:  # noqa: BLE001
            log.warning("SoundCloud natija bo'lmadi: %s", short_err(err))
            shutil.rmtree(workdir, ignore_errors=True)
            os.makedirs(workdir, exist_ok=True)
    raise NothingFound(first_err)


def gallery_download(url: str, workdir: str) -> list[Path]:
    cmd = [sys.executable, "-m", "gallery_dl", "-D", workdir, "--range", "1-20"]
    if COOKIE_FILE:
        cmd += ["--cookies", COOKIE_FILE]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        log.warning("gallery-dl: %s", (r.stderr or r.stdout)[-500:])
    files = [p for p in list_files(workdir) if p.suffix.lower() in PHOTO_EXT | VIDEO_EXT]
    if not files:
        raise NothingFound()
    return files


def search_music(query: str, count: int = SEARCH_COUNT, by_date: bool = False,
                 songs_only: bool = False) -> list[dict]:
    """YouTube'dan (bo'lmasa SoundCloud'dan) qidiradi."""
    prefixes = (["ytsearchdate", "ytsearch"] if by_date else ["ytsearch"]) + ["scsearch"]
    for prefix in prefixes:
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
        if COOKIE_FILE:
            opts["cookiefile"] = COOKIE_FILE
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"{prefix}{count}:{query}", download=False) or {}
        except Exception as e:  # noqa: BLE001
            note_err(f"qidiruv {prefix}", e)
            log.warning("%s qidiruv xatosi: %s", prefix, short_err(e))
            continue
        results = []
        for e in info.get("entries") or []:
            if not e:
                continue
            url = e.get("url") or e.get("webpage_url")
            if not url:
                continue
            if prefix.startswith("ytsearch") and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={e.get('id') or url}"
            results.append({"url": url, "title": e.get("title") or "—",
                            "artist": e.get("uploader") or e.get("channel") or "",
                            "duration": e.get("duration")})
        if songs_only:
            songs = [r for r in results if not r["duration"] or 60 <= r["duration"] <= 900]
            results = songs or results
        if results:
            return results
    return []


def search_first(queries: list[str], count: int, by_date: bool = False) -> list[dict]:
    for q in queries:
        r = search_music(q, count, by_date, True)
        if r:
            return r
    return []


def ffprobe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def probe_video(path: Path) -> tuple[int, int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height:format=duration",
                        "-of", "default=nw=1", str(path)], capture_output=True, text=True, timeout=60)
    d = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    try:
        return int(float(d.get("duration", 0))), int(d.get("width", 0)), int(d.get("height", 0))
    except ValueError:
        return 0, 0, 0


def split_media(path: Path, limit: int = PART_LIMIT, max_size: int = SPLIT_MAX) -> list[Path]:
    """Katta faylni qayta kodlamasdan, har biri `limit` dan kichik qismlarga bo'ladi."""
    size = path.stat().st_size
    if size <= limit:
        return [path]
    if size > max_size:
        raise TooBig()
    duration = ffprobe_duration(path)
    if duration <= 0:
        raise TooBig()
    parts = math.ceil(size / (limit * 0.85))
    for attempt in range(4):
        seg = max(5.0, duration / parts)
        outdir = path.parent / f"_parts{attempt}"
        outdir.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:v?", "-map", "0:a?",
                        "-c", "copy", "-f", "segment", "-segment_time", f"{seg:.2f}",
                        "-reset_timestamps", "1", str(outdir / f"qism_%03d{path.suffix}")],
                       check=True, timeout=1800)
        out = sorted(outdir.iterdir())
        if out and all(p.stat().st_size <= limit for p in out):
            path.unlink(missing_ok=True)
            return out
        shutil.rmtree(outdir, ignore_errors=True)
        parts = math.ceil(parts * 1.6)
    raise TooBig()


# ======================= Musiqa aniqlash (Shazam) =======================
_shazam_cls = None


def load_shazam():
    """shazamio kutubxonasini yuklaydi; o'rnatilmagan bo'lsa, o'zi o'rnatadi."""
    global _shazam_cls
    if _shazam_cls:
        return _shazam_cls
    try:
        from shazamio import Shazam
    except ImportError:
        log.info("shazamio o'rnatilmoqda...")
        subprocess.run([sys.executable, "-m", "pip", "install", "--no-cache-dir",
                        "--break-system-packages", "shazamio"], check=True, timeout=600)
        from shazamio import Shazam
    _shazam_cls = Shazam
    return Shazam


def make_sample(src: Path, out: Path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-t", "25", "-vn",
                    "-ac", "1", "-ar", "44100", str(out)], check=True, timeout=180)


async def recognize_song(path: Path) -> tuple[str, str] | None:
    Shazam = await asyncio.to_thread(load_shazam)
    sh = Shazam()
    fn = getattr(sh, "recognize", None) or sh.recognize_song
    out = await fn(str(path))
    track = (out or {}).get("track")
    if not track:
        return None
    return track.get("subtitle") or "", track.get("title") or ""


# ======================= Yuborish =======================
async def bot_tag(bot: Bot) -> str:
    return f"\n\n🤖 @{(await bot.me()).username}"


async def send_big(chat_id: int, file: Path, caption: str, kind: str,
                   title: str = "", artist: str = "", duration=None) -> bool:
    """50 MB dan katta faylni MTProto orqali (2 GB gacha) yuboradi."""
    if not tclient or chat_id <= 0:
        return False
    try:
        from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo, InputPeerUser
        peer = InputPeerUser(chat_id, 0)
        if kind == "video":
            dur, w, h = await asyncio.to_thread(probe_video, file)
            attrs = [DocumentAttributeVideo(duration=dur, w=w, h=h, supports_streaming=True)]
            await tclient.send_file(peer, str(file), caption=caption[:1000], attributes=attrs,
                                    supports_streaming=True, force_document=False)
        else:
            dur = int(duration or ffprobe_duration(file))
            attrs = [DocumentAttributeAudio(duration=dur, title=title[:64], performer=artist[:64])]
            await tclient.send_file(peer, str(file), caption=caption[:1000], attributes=attrs,
                                    force_document=False)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Katta fayl MTProto orqali yuborilmadi: %s", e)
        return False


async def send_video_parts(msg: Message, uid: int, file: Path, title: str):
    tag = await bot_tag(msg.bot)
    if file.stat().st_size > PART_LIMIT and tclient:
        big = await asyncio.to_thread(split_media, file, BIG_LIMIT, MAX_TOTAL)
        n = len(big)
        for i, p in enumerate(big, 1):
            label = escape(title) + (f"\n{tr(uid, 'part', i=i, n=n)}" if n > 1 else "")
            if await send_big(msg.chat.id, p, f"{label}{tag}", "video"):
                continue
            if i == 1 and n == 1:
                break                              # katta rejim ishlamadi — oddiy usulga o'tamiz
            raise RuntimeError("Katta fayl qismlari to'liq yuborilmadi")
        else:
            return
    parts = await asyncio.to_thread(split_media, file)
    n = len(parts)
    for i, p in enumerate(parts, 1):
        label = escape(title) + (f"\n{tr(uid, 'part', i=i, n=n)}" if n > 1 else "")
        await msg.answer_video(FSInputFile(p), caption=(label + tag)[:1000], supports_streaming=True)


async def send_audio_parts(msg: Message, uid: int, file: Path, title: str, artist: str, duration):
    tag = await bot_tag(msg.bot)
    if file.stat().st_size > PART_LIMIT and tclient:
        big = await asyncio.to_thread(split_media, file, BIG_LIMIT, MAX_TOTAL)
        n = len(big)
        for i, p in enumerate(big, 1):
            t = title if n == 1 else f"{title} ({i}/{n})"
            if await send_big(msg.chat.id, p, tag.strip(), "audio", t, artist, duration if n == 1 else None):
                continue
            if i == 1 and n == 1:
                break                              # katta rejim ishlamadi — oddiy usulga o'tamiz
            raise RuntimeError("Katta fayl qismlari to'liq yuborilmadi")
        else:
            return
    parts = await asyncio.to_thread(split_media, file)
    n = len(parts)
    for i, p in enumerate(parts, 1):
        t = title if n == 1 else f"{title} ({i}/{n})"
        await msg.answer_audio(FSInputFile(p, filename=f"{t[:60]}{p.suffix}"), title=t[:64],
                               performer=artist[:64] or None,
                               duration=int(duration) if (duration and n == 1) else None,
                               caption=tag.strip())


async def send_album(msg: Message, uid: int, files: list[Path]):
    tag = (await bot_tag(msg.bot)).strip()
    media, extra = [], []
    for p in files:
        size, ext = p.stat().st_size, p.suffix.lower()
        if ext in PHOTO_EXT and size <= PHOTO_LIMIT:
            media.append(InputMediaPhoto(media=FSInputFile(p)))
        elif ext in VIDEO_EXT and size <= PART_LIMIT:
            media.append(InputMediaVideo(media=FSInputFile(p), supports_streaming=True))
        else:
            extra.append(p)
    for i in range(0, len(media), 10):
        chunk = media[i:i + 10]
        chunk[0].caption = tag
        if len(chunk) == 1:
            m = chunk[0]
            if isinstance(m, InputMediaPhoto):
                await msg.answer_photo(m.media, caption=tag)
            else:
                await msg.answer_video(m.media, caption=tag, supports_streaming=True)
        else:
            await msg.answer_media_group(chunk)
    for p in extra:
        if p.suffix.lower() in VIDEO_EXT:
            await send_video_parts(msg, uid, p, p.stem)
        elif p.stat().st_size <= PART_LIMIT:
            await msg.answer_document(FSInputFile(p), caption=tag)


# ======================= Qidiruv ro'yxati (sahifalab) =======================
def render_list(uid: int, key: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    data = searches[key]
    results = data["results"]
    pages = max(1, math.ceil(len(results) / PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    chunk = results[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    lines = [data["head"]]
    for i, r in enumerate(chunk):
        dur = fmt_dur(r["duration"])
        lines.append(f"{NUM[i]} {escape(r['title'][:70])}" + (f" · <i>{dur}</i>" if dur else ""))
    nums = [InlineKeyboardButton(text=NUM[i], callback_data=f"s:{key}:{page * PAGE_SIZE + i}")
            for i in range(len(chunk))]
    rows = [nums[:5], nums[5:]] if len(nums) > 5 else [nums]
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"p:{key}:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"p:{key}:{page + 1}"))
    rows.append(nav)
    rows.append([InlineKeyboardButton(text=tr(uid, "close"), callback_data="close")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def show_results(target: Message, uid: int, results: list[dict], head: str, edit: Message | None = None):
    key = remember(searches, {"results": results, "head": head})
    text, kb = render_list(uid, key, 0)
    if edit:
        await edit.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    else:
        await target.answer(text, reply_markup=kb, disable_web_page_preview=True)


# ======================= Handlerlar =======================
@router.message(CommandStart())
async def cmd_start(message: Message):
    uid = message.from_user.id
    await message.answer(tr(uid, "welcome"), reply_markup=menu_kb(uid))


@router.message(Command("help"))
async def cmd_help(message: Message):
    uid = message.from_user.id
    await message.answer(tr(uid, "help"), reply_markup=menu_kb(uid))


def yt_probe() -> list[str]:
    """YouTube'ga kirish usullarini sinaydi (tashxis uchun)."""
    out = []
    for cs in YT_CLIENTS:
        o = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 20}
        if COOKIE_FILE:
            o["cookiefile"] = COOKIE_FILE
        if cs:
            o["extractor_args"] = {"youtube": {"player_client": cs}}
        name = "/".join(cs) if cs else "default"
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=jNQXAC9IVRw", download=False)
            fm = len([f for f in (info or {}).get("formats", []) if f.get("url")])
            out.append(f"✅ {name}: ishlaydi ({fm} format)")
        except Exception as e:  # noqa: BLE001
            out.append(f"❌ {name}: {short_err(e)[:90]}")
    return out


@router.message(Command("debug"))
async def cmd_debug(message: Message):
    status = await message.answer("🔧 Tekshirilmoqda (1 daqiqagacha)...")
    cookie_info = "yo'q"
    if COOKIE_FILE:
        try:
            txt = Path(COOKIE_FILE).read_text(encoding="utf-8", errors="ignore")
            n = sum(1 for ln in txt.splitlines() if ln.strip() and not ln.startswith("#"))
            cookie_info = f"bor ({n} ta qator, youtube: {'ha' if 'youtube' in txt else 'YOQ'})"
        except Exception:  # noqa: BLE001
            cookie_info = "o'qib bo'lmadi"
    probe = await asyncio.to_thread(yt_probe)
    head = (f"yt-dlp: {yt_dlp.version.__version__}\nCookies: {cookie_info}\n"
            f"Katta fayl (Telethon): {'yoqilgan' if tclient else 'o`chiq'}\n"
            f"deno: {'bor' if shutil.which('deno') else 'YOQ'} · ffmpeg: {'bor' if shutil.which('ffmpeg') else 'YOQ'}\n\n")
    errs = "\n".join(last_errors[-4:]) or "—"
    await status.edit_text(escape(head) + "\n".join(escape(x) for x in probe)
                           + "\n\nSo'nggi xatolar:\n" + escape(errs)[:1500])


@router.message(Command("lang"))
async def cmd_lang(message: Message):
    await ask_language(message)


async def ask_language(message: Message):
    uid = message.from_user.id
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=name, callback_data=f"lang:{code}") for code, name in LANG_NAMES.items()]])
    await message.answer(tr(uid, "lang_choose"), reply_markup=kb)


@router.callback_query(F.data.startswith("lang:"))
async def cb_lang(call: CallbackQuery):
    uid = call.from_user.id
    langs[uid] = call.data.split(":", 1)[1]
    await call.answer()
    await call.message.delete()
    await call.message.answer(tr(uid, "lang_set"), reply_markup=menu_kb(uid))


@router.message(F.text.in_(set(MENU_ACTIONS)))
async def menu_button(message: Message):
    uid = message.from_user.id
    action = MENU_ACTIONS[message.text]
    if action == "help":
        await message.answer(tr(uid, "help"), reply_markup=menu_kb(uid))
    elif action == "lang":
        await ask_language(message)
    elif action in ("search", "video", "photo", "shazam"):
        await message.answer(tr(uid, f"ask_{action}"))
    else:  # new / top
        status = await message.answer(tr(uid, "loading_list"))
        if action == "new":
            results = await asyncio.to_thread(
                search_first, ["yangi o'zbekcha qo'shiqlar 2026", "o'zbek qo'shiqlari yangi",
                               "uzbek music new"], 30, True)
        else:
            results = await asyncio.to_thread(
                search_first, ["eng mashhur o'zbek qo'shiqlari 2026", "top o'zbek qo'shiqlar",
                               "uzbek music top hits"], 30)
        if not results:
            await status.edit_text(tr(uid, "no_results"))
            return
        await show_results(message, uid, results, tr(uid, f"title_{action}"), edit=status)


@router.message(F.text.regexp(URL_RE))
async def got_link(message: Message):
    uid = message.from_user.id
    url = URL_RE.search(message.text).group(0)
    key = remember(links, url)
    is_yt = bool(YT_ID_RE.search(url))
    rows = [[InlineKeyboardButton(text="🎬 Video", callback_data=f"dl:video:{key}"),
             InlineKeyboardButton(text="🎵 MP3", callback_data=f"dl:mp3:{key}")]]
    if is_yt:
        rows.append([InlineKeyboardButton(text="🎬 HD 1080p", callback_data=f"dl:hd:{key}"),
                     InlineKeyboardButton(text=tr(uid, "cover_btn"), callback_data=f"dl:thumb:{key}")])
    else:
        rows.append([InlineKeyboardButton(text=tr(uid, "photo_btn"), callback_data=f"dl:photo:{key}")])
    await message.reply(tr(uid, "what"), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(F.voice | F.audio | F.video_note | F.video)
async def got_media_for_shazam(message: Message):
    uid = message.from_user.id
    obj = message.voice or message.audio or message.video_note or message.video
    if (obj.file_size or 0) > VOICE_LIMIT:
        await message.answer(tr(uid, "sh_big"))
        return
    status = await message.answer(tr(uid, "sh_work"))
    workdir = tempfile.mkdtemp(prefix="sh_")
    try:
        src = Path(workdir) / "in.bin"
        await message.bot.download(obj, destination=src)
        sample = Path(workdir) / "sample.wav"
        await asyncio.to_thread(make_sample, src, sample)
        found = await recognize_song(sample)
        if not found:
            await status.edit_text(tr(uid, "sh_fail"))
            return
        artist, title = found
        results = await asyncio.to_thread(search_music, f"{artist} {title}", 16)
        head = tr(uid, "sh_found", a=escape(artist), t=escape(title))
        if results:
            await show_results(message, uid, results, head + "\n", edit=status)
        else:
            await status.edit_text(f"🎶 <b>{escape(artist)}</b> — {escape(title)}")
    except ImportError:
        await status.edit_text(tr(uid, "sh_na"))
    except Exception as e:  # noqa: BLE001
        log.exception("Shazam xatosi")
        await status.edit_text(tr(uid, "sh_na" if "shazam" in str(e).lower() else "sh_fail"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.message(F.text & ~F.text.startswith("/"))
async def got_query(message: Message):
    uid = message.from_user.id
    query = message.text.strip()
    if len(query) < 2:
        return
    status = await message.answer(tr(uid, "searching", q=escape(query[:60])))
    results = await asyncio.to_thread(search_music, query)
    if not results:
        await status.edit_text(tr(uid, "no_results"))
        return
    await show_results(message, uid, results, tr(uid, "results"), edit=status)


@router.message()
async def other(message: Message):
    uid = message.from_user.id
    await message.answer(tr(uid, "ask_search"), reply_markup=menu_kb(uid))


@router.callback_query(F.data == "close")
async def cb_close(call: CallbackQuery):
    await call.answer()
    await call.message.delete()


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery):
    await call.answer()


@router.callback_query(F.data.startswith("p:"))
async def cb_page(call: CallbackQuery):
    uid = call.from_user.id
    _, key, page = call.data.split(":")
    if key not in searches:
        await call.answer(tr(uid, "expired"), show_alert=True)
        return
    text, kb = render_list(uid, key, int(page))
    await call.answer()
    await call.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)


@router.callback_query(F.data.startswith("s:"))
async def cb_song(call: CallbackQuery):
    uid = call.from_user.id
    _, key, idx = call.data.split(":")
    data = searches.get(key)
    if not data:
        await call.answer(tr(uid, "expired"), show_alert=True)
        return
    song = data["results"][int(idx)]
    await call.answer(song["title"][:60])
    status = await call.message.answer(tr(uid, "downloading", t=escape(song["title"][:70])))
    workdir = tempfile.mkdtemp(prefix="dl_")
    try:
        async with semaphore:
            file, title, artist, dur = await asyncio.to_thread(
                audio_with_fallback, song["url"], song["title"], workdir)
            await status.edit_text(tr(uid, "sending"))
            await send_audio_parts(call.message, uid, file, title, artist, dur)
        await status.delete()
    except TooBig:
        await status.edit_text(tr(uid, "too_big"))
    except (NothingFound, yt_dlp.utils.DownloadError) as e:
        log.warning("Qo'shiq yuklanmadi: %s", short_err(e))
        await status.edit_text(tr(uid, "song_fail"))
    except Exception:
        log.exception("Kutilmagan xato (qo'shiq)")
        await status.edit_text(tr(uid, "err"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.callback_query(F.data.startswith("dl:"))
async def cb_download(call: CallbackQuery):
    uid = call.from_user.id
    _, mode, key = call.data.split(":", 2)
    url = links.get(key)
    if not url:
        await call.answer(tr(uid, "expired"), show_alert=True)
        return
    await call.answer()

    if mode == "thumb":
        m = YT_ID_RE.search(url)
        if m:
            for q in ("maxresdefault", "hqdefault"):
                try:
                    await call.message.answer_photo(f"https://i.ytimg.com/vi/{m.group(1)}/{q}.jpg",
                                                    caption=(await bot_tag(call.bot)).strip())
                    return
                except Exception:  # noqa: BLE001
                    continue
        await call.message.answer(tr(uid, "dl_fail"))
        return

    status = await call.message.edit_text(tr(uid, "loading"))
    workdir = tempfile.mkdtemp(prefix="dl_")
    try:
        async with semaphore:
            if mode == "mp3":
                file, title, artist, dur = await asyncio.to_thread(ytdlp_audio, url, workdir)
                await status.edit_text(tr(uid, "sending"))
                await send_audio_parts(call.message, uid, file, title, artist, dur)
            elif mode == "photo":
                files = await asyncio.to_thread(gallery_download, url, workdir)
                await status.edit_text(tr(uid, "sending_n", n=len(files)))
                await send_album(call.message, uid, files)
            else:  # video / hd
                height = 1080 if mode == "hd" else 720
                try:
                    file, title = await asyncio.to_thread(ytdlp_video, url, workdir, height)
                except yt_dlp.utils.DownloadError as e:
                    log.info("yt-dlp video bo'lmadi, gallery-dl bilan urinamiz: %s", short_err(e))
                    shutil.rmtree(workdir, ignore_errors=True)
                    os.makedirs(workdir, exist_ok=True)
                    files = await asyncio.to_thread(gallery_download, url, workdir)
                    await status.edit_text(tr(uid, "sending"))
                    await send_album(call.message, uid, files)
                    await status.delete()
                    return
                await status.edit_text(tr(uid, "sending"))
                await send_video_parts(call.message, uid, file, title)
        await status.delete()
    except TooBig:
        await status.edit_text(tr(uid, "too_big"))
    except NothingFound:
        await status.edit_text(tr(uid, "no_media"))
    except yt_dlp.utils.DownloadError as e:
        log.warning("DownloadError: %s", short_err(e))
        await status.edit_text(tr(uid, "dl_fail"))
    except Exception:
        log.exception("Kutilmagan xato")
        await status.edit_text(tr(uid, "err"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ======================= Ishga tushirish =======================
async def set_commands(bot: Bot):
    await bot.set_my_commands([
        BotCommand(command="start", description="Menu / Меню"),
        BotCommand(command="help", description="Yordam / Помощь / Help"),
        BotCommand(command="lang", description="Til / Язык / Language"),
    ])


async def start_telethon():
    global tclient
    if not BIG_MODE:
        return
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        c = TelegramClient(StringSession(), int(TG_API_ID), TG_API_HASH)
        await c.start(bot_token=BOT_TOKEN)
        tclient = c
        log.info("Telethon ulandi: 2 GB gacha fayl yuborish yoqilgan")
    except Exception as e:  # noqa: BLE001
        log.warning("Telethon ishga tushmadi (50 MB dan kattalar qismlarga bo'linadi): %s", e)


async def on_startup(bot: Bot, dispatcher: Dispatcher):
    await start_telethon()
    await set_commands(bot)
    await bot.set_webhook(f"{BASE_URL}{WEBHOOK_PATH}", secret_token=WEBHOOK_SECRET,
                          allowed_updates=dispatcher.resolve_used_update_types())
    log.info("Webhook o'rnatildi: %s%s", BASE_URL, WEBHOOK_PATH)


async def health(_request):
    return web.Response(text="Mashrabov bot ishlayapti ✅")


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN o'zgaruvchisi berilmagan!")

    bot = Bot(BOT_TOKEN, session=AiohttpSession(timeout=900),
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if BASE_URL:
        dp.startup.register(on_startup)
        app = web.Application()
        app.router.add_get("/", health)
        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=WEBHOOK_SECRET).register(
            app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)
        web.run_app(app, host="0.0.0.0", port=PORT)
    else:
        async def run():
            await start_telethon()
            await set_commands(bot)
            await bot.delete_webhook(drop_pending_updates=False)
            log.info("Polling rejimida ishga tushdi")
            await dp.start_polling(bot)
        asyncio.run(run())


if __name__ == "__main__":
    main()

