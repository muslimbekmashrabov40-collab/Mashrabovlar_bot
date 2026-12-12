"""
Mashrabov bot — qo'shiq qidirish, video / MP3 / rasm / albom yuklab beruvchi Telegram bot.

Imkoniyatlar:
  * Qo'shiq nomini yozing -> ro'yxat chiqadi -> tanlang -> MP3/M4A keladi
  * YouTube, Instagram, TikTok, Facebook, X, Pinterest linklari:
      🎬 Video · 🎵 MP3 · 🖼 Rasm/albom (YouTube uchun — muqova)
  * 50 MB dan katta fayllar avtomatik qismlarga bo'linib yuboriladi

Ishga tushirish:
  * Render (server) da — WEBHOOK rejimi (RENDER_EXTERNAL_URL avtomatik beriladi)
  * Kompyuterda — POLLING rejimi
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

PART_LIMIT = 48 * 1024 * 1024        # Telegram bot cheklovi 50 MB — har bir qism shundan kichik
PHOTO_LIMIT = 10 * 1024 * 1024       # Rasm sifatida yuborish cheklovi
TG_API_ID = os.getenv("TG_API_ID", "").strip()
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
BIG_MODE = bool(TG_API_ID and TG_API_HASH)          # 2 GB gacha yuborish yoqilganmi
SPLIT_MAX = 400 * 1024 * 1024                        # qismlarga bo'lib yuborish chegarasi
MAX_TOTAL = (1900 if BIG_MODE else 400) * 1024 * 1024   # bitta yuklash uchun eng katta hajm
tclient = None                                       # Telethon (MTProto) mijozi, katta fayllar uchun
MAX_PARALLEL = 2                     # Bir vaqtda nechta yuklash
SEARCH_COUNT = 8                     # Qidiruv natijalari soni

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
YT_ID_RE = re.compile(
    r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/))([\w-]{11})"
)
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp"}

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
links: dict[str, str] = {}               # qisqa kalit -> link
searches: dict[str, list[dict]] = {}     # qisqa kalit -> qidiruv natijalari


class TooBig(Exception):
    pass


class NothingFound(Exception):
    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


def short_err(e: Exception) -> str:
    t = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    t = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*\S+:\s*)?", "", t.strip())
    return escape(t[:230])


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


# ======================= Menyu =======================
BTN_SEARCH = "🔎 Qo'shiq qidirish"
BTN_VIDEO = "🎬 Video yuklash"
BTN_PHOTO = "🖼 Rasm yuklash"
BTN_MP3 = "🎵 Videodan MP3"
BTN_HELP = "ℹ️ Yordam"

MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_SEARCH), KeyboardButton(text=BTN_VIDEO)],
        [KeyboardButton(text=BTN_PHOTO), KeyboardButton(text=BTN_MP3)],
        [KeyboardButton(text=BTN_HELP)],
    ],
    resize_keyboard=True,
    input_field_placeholder="Qo'shiq nomi yoki link yuboring...",
)

WELCOME = (
    "✨ <b>Mashrabov Bot</b> ✨\n\n"
    "🔵 <b>Musiqa</b>\n"
    "🔎 Istalgan qo'shiq nomini yozing — topib, MP3 qilib beraman.\n\n"
    "🟢 <b>Video va rasm yuklash</b>\n"
    "📸 Instagram · 🎵 TikTok · ▶️ YouTube · 📘 Facebook · 𝕏 · 📌 Pinterest\n"
    "⚡ Linkni yuboring: video, rasm yoki albomni yuklab beraman.\n\n"
    "🟣 <b>Qo'shimcha</b>\n"
    "🎵 Videodan MP3 · 🖼 YouTube muqovasi\n"
    "📦 50 MB dan katta videolar qismlarga bo'lib yuboriladi.\n\n"
    "👇 Menyudan tanlang yoki to'g'ridan-to'g'ri yozing."
)

HELP = (
    "ℹ️ <b>Qanday ishlatiladi</b>\n\n"
    "🔎 <b>Qo'shiq topish:</b> qo'shiq yoki ijrochi nomini yozing, masalan:\n"
    "<code>Shohjahon Jo'rayev Zebo</code>\n"
    "Ro'yxatdan raqamni bosing — qo'shiq keladi.\n\n"
    "🎬 <b>Video / 🖼 Rasm / 🎵 MP3:</b> linkni yuboring va kerakli tugmani bosing.\n\n"
    "📦 Fayl 50 MB dan katta bo'lsa, bir nechta qismga bo'lib yuboraman "
    f"(eng ko'pi {MAX_TOTAL // (1024 * 1024)} MB gacha).\n\n"
    "⏳ Bot 15 daqiqa ishlatilmasa uxlaydi — birinchi javob 1 daqiqagacha kechikishi mumkin."
)


# ======================= Yuklab olish (sinxron, alohida oqimda) =======================
def ydl_opts(workdir: str) -> dict:
    o = {
        "outtmpl": f"{workdir}/%(title).60B [%(id)s].%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": MAX_TOTAL,
        "socket_timeout": 30,
        "retries": 3,
    }
    if COOKIE_FILE:
        o["cookiefile"] = COOKIE_FILE
    return o


def list_files(workdir: str) -> list[Path]:
    return sorted(
        (p for p in Path(workdir).rglob("*") if p.is_file() and not p.name.endswith((".part", ".json"))),
        key=lambda p: p.name,
    )


def ytdlp_video(url: str, workdir: str) -> tuple[Path, str]:
    opts = ydl_opts(workdir)
    opts["format"] = (
        "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/"
        "bv*[height<=720]+ba/b[height<=720]/b"
    )
    opts["merge_output_format"] = "mp4"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True) or {}
    files = [p for p in list_files(workdir) if p.suffix.lower() in VIDEO_EXT]
    if not files:
        raise TooBig()
    return max(files, key=lambda p: p.stat().st_size), info.get("title") or "Video"


def ytdlp_audio(url: str, workdir: str) -> tuple[Path, str, str, int | None]:
    opts = ydl_opts(workdir)
    opts["format"] = "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True) or {}
    if "entries" in info:                         # scsearch kabi qidiruvlar
        info = next((e for e in info["entries"] if e), {}) or {}
    files = list_files(workdir)
    if not files:
        raise NothingFound()
    src = max(files, key=lambda p: p.stat().st_size)
    if src.suffix.lower() not in (".m4a", ".mp3"):
        out = src.with_suffix(".mp3")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn",
             "-c:a", "libmp3lame", "-b:a", "128k", str(out)],
            check=True, timeout=900,
        )
        src.unlink(missing_ok=True)
        src = out
    title = info.get("track") or info.get("title") or "Audio"
    artist = info.get("artist") or info.get("uploader") or info.get("channel") or ""
    return src, title, artist, info.get("duration")


def clean_title(title: str) -> str:
    """'Shohjahon Jo'rayev - Zebo (Official Music Video)' -> 'Shohjahon Jo'rayev Zebo'"""
    t = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", title)
    t = re.sub(r"(?i)\b(official|music|video|audio|clip|klip|lyrics?|hd|4k|mv|premyera|premiere)\b", " ", t)
    t = re.sub(r"#\S+|[|/\\_\-–—:]+", " ", t)
    return re.sub(r"\s+", " ", t).strip() or title


def audio_with_fallback(url: str, title: str, workdir: str):
    """Avval asl manbadan, bo'lmasa SoundCloud'dan (bir nechta natija bilan) yuklaydi."""
    first_err = ""
    try:
        return ytdlp_audio(url, workdir)
    except (yt_dlp.utils.DownloadError, NothingFound) as e:
        if "soundcloud" in url:
            raise
        first_err = short_err(e)
        log.warning("Asl manbadan bo'lmadi (%s): %s", url, str(e)[:300])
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
            log.warning("SoundCloud natija bo'lmadi: %s", str(err)[:200])
            shutil.rmtree(workdir, ignore_errors=True)
            os.makedirs(workdir, exist_ok=True)
    raise NothingFound(first_err)


def gallery_download(url: str, workdir: str) -> list[Path]:
    cmd = [sys.executable, "-m", "gallery_dl", "-D", workdir, "--range", "1-20"]
    if COOKIE_FILE:
        cmd += ["--cookies", COOKIE_FILE]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if r.returncode != 0:
        log.warning("gallery-dl: %s", (r.stderr or r.stdout)[-500:])
    files = [p for p in list_files(workdir) if p.suffix.lower() in PHOTO_EXT | VIDEO_EXT]
    if not files:
        raise NothingFound()
    return files


def search_songs(query: str) -> list[dict]:
    """Avval YouTube, bo'lmasa SoundCloud'dan qidiradi."""
    for prefix in ("ytsearch", "scsearch"):
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
        if COOKIE_FILE:
            opts["cookiefile"] = COOKIE_FILE
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"{prefix}{SEARCH_COUNT}:{query}", download=False) or {}
        except Exception as e:  # noqa: BLE001
            log.warning("%s qidiruv xatosi: %s", prefix, e)
            continue
        results = []
        for e in info.get("entries") or []:
            if not e:
                continue
            url = e.get("url") or e.get("webpage_url")
            if not url:
                continue
            if prefix == "ytsearch" and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={e.get('id') or url}"
            results.append({
                "url": url,
                "title": e.get("title") or "Nomsiz",
                "artist": e.get("uploader") or e.get("channel") or "",
                "duration": e.get("duration"),
            })
        if results:
            return results
    return []


def ffprobe_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def split_media(path: Path) -> list[Path]:
    """50 MB dan katta faylni qayta kodlamasdan (tez) qismlarga bo'ladi."""
    size = path.stat().st_size
    if size <= PART_LIMIT:
        return [path]
    if size > SPLIT_MAX:
        raise TooBig()
    duration = ffprobe_duration(path)
    if duration <= 0:
        raise TooBig()
    parts = math.ceil(size / (PART_LIMIT * 0.85))
    for attempt in range(4):
        seg = max(5.0, duration / parts)
        outdir = path.parent / f"_parts{attempt}"
        outdir.mkdir(exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(path),
             "-map", "0:v?", "-map", "0:a?", "-c", "copy",
             "-f", "segment", "-segment_time", f"{seg:.2f}", "-reset_timestamps", "1",
             str(outdir / f"qism_%03d{path.suffix}")],
            check=True, timeout=900,
        )
        out = sorted(outdir.iterdir())
        if out and all(p.stat().st_size <= PART_LIMIT for p in out):
            path.unlink(missing_ok=True)
            return out
        shutil.rmtree(outdir, ignore_errors=True)
        parts = math.ceil(parts * 1.6)
    raise TooBig()


# ======================= Yuborish =======================
async def bot_tag(bot: Bot) -> str:
    return f"\n\n🤖 @{(await bot.me()).username}"


def probe_video(path: Path) -> tuple[int, int, int]:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration",
         "-of", "default=nw=1", str(path)],
        capture_output=True, text=True, timeout=60)
    d = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    try:
        return int(float(d.get("duration", 0))), int(d.get("width", 0)), int(d.get("height", 0))
    except ValueError:
        return 0, 0, 0


async def send_big(chat_id: int, file: Path, caption: str, kind: str,
                   title: str = "", artist: str = "", duration=None) -> bool:
    """50 MB dan katta faylni MTProto orqali (2 GB gacha) yuboradi. Muvaffaqiyatsiz bo'lsa False."""
    if not tclient or chat_id <= 0:
        return False
    try:
        from telethon.tl.types import (
            DocumentAttributeAudio, DocumentAttributeVideo, InputPeerUser)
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


async def send_video_parts(msg: Message, file: Path, title: str):
    if file.stat().st_size > PART_LIMIT:
        tag0 = await bot_tag(msg.bot)
        if await send_big(msg.chat.id, file, f"{title}{tag0}", "video"):
            return
    parts = await asyncio.to_thread(split_media, file)
    tag = await bot_tag(msg.bot)
    n = len(parts)
    for i, p in enumerate(parts, 1):
        label = f"{escape(title)}" + (f"\n📦 Qism {i}/{n}" if n > 1 else "")
        await msg.answer_video(FSInputFile(p), caption=(label + tag)[:1000], supports_streaming=True)


async def send_audio_parts(msg: Message, file: Path, title: str, artist: str, duration):
    if file.stat().st_size > PART_LIMIT:
        tag0 = await bot_tag(msg.bot)
        if await send_big(msg.chat.id, file, tag0.strip(), "audio", title, artist, duration):
            return
    parts = await asyncio.to_thread(split_media, file)
    tag = await bot_tag(msg.bot)
    n = len(parts)
    for i, p in enumerate(parts, 1):
        t = title if n == 1 else f"{title} ({i}/{n})"
        await msg.answer_audio(
            FSInputFile(p, filename=f"{t[:60]}{p.suffix}"),
            title=t[:64], performer=artist[:64] or None,
            duration=int(duration) if (duration and n == 1) else None,
            caption=tag.strip(),
        )


async def send_album(msg: Message, files: list[Path]):
    tag = (await bot_tag(msg.bot)).strip()
    media, extra = [], []
    for p in files:
        size = p.stat().st_size
        ext = p.suffix.lower()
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
            await send_video_parts(msg, p, p.stem)
        elif p.stat().st_size <= PART_LIMIT:
            await msg.answer_document(FSInputFile(p), caption=tag)


# ======================= Handlerlar =======================
@router.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(WELCOME, reply_markup=MENU)


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message):
    await message.answer(HELP, reply_markup=MENU)


@router.message(F.text == BTN_SEARCH)
async def btn_search(message: Message):
    await message.answer("🔎 Qo'shiq yoki ijrochi nomini yozing:\n<i>Masalan: Ulug'bek Rahmatullayev</i>")


@router.message(F.text == BTN_VIDEO)
async def btn_video(message: Message):
    await message.answer("🎬 Video linkini yuboring (YouTube, Instagram, TikTok, Facebook, X, Pinterest).")


@router.message(F.text == BTN_PHOTO)
async def btn_photo(message: Message):
    await message.answer("🖼 Instagram post / Pinterest / X linkini yuboring — rasm yoki albomni yuklab beraman.\n"
                         "YouTube linki yuborsangiz — videoning muqovasini beraman.")


@router.message(F.text == BTN_MP3)
async def btn_mp3(message: Message):
    await message.answer("🎵 Video linkini yuboring va <b>🎵 MP3</b> tugmasini bosing.")


@router.message(F.text.regexp(URL_RE))
async def got_link(message: Message):
    url = URL_RE.search(message.text).group(0)
    key = remember(links, url)
    is_yt = bool(YT_ID_RE.search(url))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎬 Video", callback_data=f"dl:video:{key}"),
            InlineKeyboardButton(text="🎵 MP3", callback_data=f"dl:mp3:{key}"),
        ],
        [InlineKeyboardButton(
            text="🖼 Muqova (rasm)" if is_yt else "🖼 Rasm / albom",
            callback_data=f"dl:{'thumb' if is_yt else 'photo'}:{key}",
        )],
    ])
    await message.reply("Nimani yuklab beray?", reply_markup=kb)


@router.message(F.text & ~F.text.startswith("/"))
async def got_query(message: Message):
    query = message.text.strip()
    if len(query) < 2:
        await message.answer("Qo'shiq nomini to'liqroq yozing 🙂")
        return
    status = await message.answer(f"🔎 «{escape(query[:60])}» qidirilmoqda...")
    results = await asyncio.to_thread(search_songs, query)
    if not results:
        await status.edit_text("😕 Hech narsa topilmadi. Boshqacha yozib ko'ring.")
        return
    key = remember(searches, results)
    lines = [f"🎵 <b>«{escape(query[:60])}»</b> bo'yicha natijalar:\n"]
    for i, r in enumerate(results, 1):
        dur = fmt_dur(r["duration"])
        artist = f" — {escape(r['artist'][:30])}" if r["artist"] else ""
        lines.append(f"<b>{i}.</b> {escape(r['title'][:70])}{artist}" + (f" <i>({dur})</i>" if dur else ""))
    lines.append("\n👇 Raqamni bosing:")
    nums = [InlineKeyboardButton(text=str(i), callback_data=f"s:{key}:{i - 1}")
            for i in range(1, len(results) + 1)]
    rows = [nums[i:i + 4] for i in range(0, len(nums), 4)]
    rows.append([InlineKeyboardButton(text="❌ Yopish", callback_data="close")])
    await status.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
                           disable_web_page_preview=True)


@router.message()
async def other(message: Message):
    await message.answer("Qo'shiq nomini yozing yoki link yuboring 🙂", reply_markup=MENU)


@router.callback_query(F.data == "close")
async def cb_close(call: CallbackQuery):
    await call.answer()
    await call.message.delete()


@router.callback_query(F.data.startswith("s:"))
async def cb_song(call: CallbackQuery):
    _, key, idx = call.data.split(":")
    results = searches.get(key)
    if not results:
        await call.answer("Natijalar eskirgan, qaytadan qidiring.", show_alert=True)
        return
    song = results[int(idx)]
    await call.answer(f"⏳ {song['title'][:40]}")
    status = await call.message.answer(f"⏳ Yuklanmoqda: <b>{escape(song['title'][:70])}</b>")
    workdir = tempfile.mkdtemp(prefix="dl_")
    try:
        async with semaphore:
            file, title, artist, dur = await asyncio.to_thread(
                audio_with_fallback, song["url"], song["title"], workdir)
            await status.edit_text("📤 Yuborilmoqda...")
            await send_audio_parts(call.message, file, title, artist, dur)
        await status.delete()
    except TooBig:
        await status.edit_text(f"❌ Fayl {MAX_TOTAL // (1024 * 1024)} MB dan katta, yuklab bo'lmadi.")
    except NothingFound as e:
        await status.edit_text(
            "❌ Bu qo'shiqni hozir yuklab bo'lmadi (YouTube ham, SoundCloud ham topolmadi).\n"
            f"<i>YouTube sababi: {e.reason or 'noma`lum'}</i>")
    except yt_dlp.utils.DownloadError as e:
        log.warning("Qo'shiq yuklanmadi: %s", e)
        await status.edit_text(f"❌ Bu qo'shiqni yuklab bo'lmadi.\n<i>Sabab: {short_err(e)}</i>")
    except Exception as e:
        log.exception("Kutilmagan xato (qo'shiq)")
        await status.edit_text(f"❌ Xatolik yuz berdi.\n<i>Sabab: {short_err(e)}</i>")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.callback_query(F.data.startswith("dl:"))
async def cb_download(call: CallbackQuery):
    _, mode, key = call.data.split(":", 2)
    url = links.get(key)
    if not url:
        await call.answer("Link eskirgan, qaytadan yuboring.", show_alert=True)
        return
    await call.answer()

    if mode == "thumb":
        vid = YT_ID_RE.search(url).group(1)
        for q in ("maxresdefault", "hqdefault"):
            try:
                await call.message.answer_photo(
                    f"https://i.ytimg.com/vi/{vid}/{q}.jpg", caption=(await bot_tag(call.bot)).strip())
                return
            except Exception:  # noqa: BLE001
                continue
        await call.message.answer("❌ Muqovani olib bo'lmadi.")
        return

    status = await call.message.edit_text("⏳ Yuklanmoqda, biroz kuting...")
    workdir = tempfile.mkdtemp(prefix="dl_")
    try:
        async with semaphore:
            if mode == "mp3":
                file, title, artist, dur = await asyncio.to_thread(ytdlp_audio, url, workdir)
                await status.edit_text("📤 Yuborilmoqda...")
                await send_audio_parts(call.message, file, title, artist, dur)
            elif mode == "photo":
                files = await asyncio.to_thread(gallery_download, url, workdir)
                await status.edit_text(f"📤 Yuborilmoqda... ({len(files)} ta fayl)")
                await send_album(call.message, files)
            else:  # video
                try:
                    file, title = await asyncio.to_thread(ytdlp_video, url, workdir)
                except yt_dlp.utils.DownloadError as e:
                    # Masalan, Instagram'dagi rasmli post — rasm sifatida olamiz
                    log.info("yt-dlp video bo'lmadi, gallery-dl bilan urinamiz: %s", e)
                    shutil.rmtree(workdir, ignore_errors=True)
                    os.makedirs(workdir, exist_ok=True)
                    files = await asyncio.to_thread(gallery_download, url, workdir)
                    await status.edit_text("📤 Yuborilmoqda...")
                    await send_album(call.message, files)
                    await status.delete()
                    return
                await status.edit_text("📤 Yuborilmoqda...")
                await send_video_parts(call.message, file, title)
        await status.delete()
    except TooBig:
        await status.edit_text(
            f"❌ Fayl {MAX_TOTAL // (1024 * 1024)} MB dan katta — tekin serverda yuklab bo'lmaydi. "
            "MP3 ni tanlab ko'ring.")
    except NothingFound:
        await status.edit_text(
            "❌ Bu linkdan rasm yoki video topilmadi. Post yopiq (private) bo'lishi mumkin.")
    except yt_dlp.utils.DownloadError as e:
        log.warning("DownloadError: %s", e)
        await status.edit_text(f"❌ Yuklab bo'lmadi.\n<i>Sabab: {short_err(e)}</i>")
    except Exception as e:
        log.exception("Kutilmagan xato")
        await status.edit_text(f"❌ Xatolik yuz berdi.\n<i>Sabab: {short_err(e)}</i>")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ======================= Ishga tushirish =======================
async def set_commands(bot: Bot):
    await bot.set_my_commands([
        BotCommand(command="start", description="Botni ishga tushirish / menyu"),
        BotCommand(command="help", description="Yordam"),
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

    bot = Bot(
        BOT_TOKEN,
        session=AiohttpSession(timeout=600),   # katta fayllarni yuborish uchun
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)

    if BASE_URL:
        dp.startup.register(on_startup)
        app = web.Application()
        app.router.add_get("/", health)
        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=WEBHOOK_SECRET).register(
            app, path=WEBHOOK_PATH
        )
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
