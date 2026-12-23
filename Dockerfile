FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Berlin \
    PPU_STATE_DIR=/data/state

RUN apt-get update && apt-get install -y --no-install-recommends adb libimage-exiftool-perl tzdata \
    && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
    && echo "${TZ}" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# umbrelOS runs the containers as uid/gid 1000 and owns the bind mounts.
RUN groupadd --gid 1000 ppu \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin ppu \
    && mkdir -p /data/archive /data/staging /data/control /data/state /home/ppu/.android \
    && chown -R 1000:1000 /data /home/ppu/.android

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

USER 1000:1000
EXPOSE 8000

# docker-compose.yml overrides this per service: uvicorn for the web UI,
# watch for the worker. A bare 'docker run' gives the loop.
CMD ["python", "-m", "app.cli", "watch", "--poll-seconds", "60"]
