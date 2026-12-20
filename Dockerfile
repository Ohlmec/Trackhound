FROM python:3.12-slim-bookworm

# ffmpeg: assembles SoundCloud's HLS streams and powers the fake-quality check.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080

# Runs as root so the /data bind mount is writable on any host without chown
# fiddling. Files it writes into the music folder are handed to PUID:PGID.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
