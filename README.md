# 🎵 Mashrabov bot

Linkdan **video** yoki **MP3** yuklab beruvchi Telegram bot (aiogram 3 + yt-dlp).
GitHub'da turadi, **Render.com**'da tekin 24/7 ishlaydi — kompyuter o'chiq bo'lsa ham.

---

## 1-qadam. Bot tokenini tayyorlang
@BotFather → `/mybots` → botingiz → **API Token**.
⚠️ Tokenni **hech qachon** kodga yozmang va GitHub'ga yuklamang.
Agar eski `bot.py` da token yozilgan bo'lsa — BotFather'da **Revoke** qilib yangisini oling.

## 2-qadam. GitHub'ga joylash
1. github.com da ro'yxatdan o'ting → **New repository** → nomi: `mashrabov-bot` → **Create**.
2. **Add file → Upload files** → shu papkadagi barcha fayllarni tashlang
   (`bot.py`, `requirements.txt`, `Dockerfile`, `render.yaml`, `.gitignore`, `README.md`).
3. **Commit changes**.

## 3-qadam. Render'da ishga tushirish (tekin)
1. render.com → **Sign in with GitHub**.
2. **New + → Blueprint** → `mashrabov-bot` reponi tanlang.
3. Render `BOT_TOKEN` ni so'raydi → tokenni yozing → **Apply**.
4. 3–5 daqiqa kuting. Logda `Webhook o'rnatildi` chiqsa — tayyor ✅
5. Telegram'da botga `/start` yozing.

> Blueprint ishlamasa: **New + → Web Service** → repo → Runtime: **Docker** → Plan: **Free** →
> Environment: `BOT_TOKEN` = tokeningiz → **Create Web Service**.

## Tekin tarif haqida
- 15 daqiqa hech kim yozmasa server "uxlaydi". Kimdir yozsa Telegram uni o'zi uyg'otadi —
  **birinchi javob ~1 daqiqa** kechikadi, xabar yo'qolmaydi, keyin tez ishlaydi.
- Oyiga 750 soat tekin — bitta bot uchun butun oyga yetadi.
- Fayl 50 MB dan oshmasligi kerak (Telegram cheklovi). Uzun videolarni MP3 qilib oling.

## YouTube ishlamay qolsa
YouTube ba'zan server IP'larini bloklaydi ("Sign in to confirm you're not a bot").
Yechim: brauzerda YouTube'ga kiring → "Get cookies.txt LOCALLY" kengaytmasi bilan
`cookies.txt` oling → Render → **Environment** → `YT_COOKIES` o'zgaruvchisini yarating va
faylning butun matnini qo'ying → **Save**. (Bu yordamchi akkaunt bilan qilish tavsiya etiladi.)

Instagram, TikTok, Facebook odatda cookiesiz ishlaydi.

## yt-dlp'ni yangilash
Saytlar o'zgarganda yt-dlp ham yangilanadi. Render → **Manual Deploy → Deploy latest commit**
bosilsa, eng yangi versiya o'rnatiladi.

## Kompyuterda sinash
```
pip install -r requirements.txt
set BOT_TOKEN=tokeningiz        (Windows)
python bot.py
```
(ffmpeg o'rnatilgan bo'lishi kerak.) Kompyuterda polling rejimida ishlaydi.
Render'dagi bot bilan bir vaqtda ishlatmang.
