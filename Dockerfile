FROM python:3.12-slim

# ffmpeg — MP3 qilish uchun; deno — yt-dlp YouTube uchun talab qiladi
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
# Har deployda yt-dlp eng yangi versiyasi o'rnatiladi
RUN pip install --no-cache-dir -U -r requirements.txt

COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
