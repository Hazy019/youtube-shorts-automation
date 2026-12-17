FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    NODE_MAJOR=22

# ── System deps: ffmpeg + everything Chromium needs for Remotion ──────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg curl ca-certificates gnupg xz-utils \
        fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji \
        libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
        libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
        libgbm1 libpango-1.0-0 libcairo2 libasound2 libatspi2.0-0 \
        libxshmfence1 libglib2.0-0 libdbus-1-3 && \
    rm -rf /var/lib/apt/lists/*

# ── Node.js (Remotion CLI) ────────────────────────────────────────────────
RUN curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - && \
    apt-get install -y --no-install-recommends nodejs && \
    rm -rf /var/lib/apt/lists/* && \
    node -v && npm -v

WORKDIR /app

# ── Python deps ───────────────────────────────────────────────────────────
COPY requirements.txt ./
RUN pip install -r requirements.txt

# ── Remotion project deps + headless Chrome (baked, so boot is fast) ──────
COPY hazy-remotion-cloud/package.json hazy-remotion-cloud/package-lock.json* ./hazy-remotion-cloud/
RUN cd hazy-remotion-cloud && npm install --no-audit --no-fund
RUN cd hazy-remotion-cloud && npx remotion browser ensure

# ── App ───────────────────────────────────────────────────────────────────
COPY . .
RUN mkdir -p review

ENV RENDER_MODE=local \
    SKIP_UPLOAD=true \
    REMOTION_CONCURRENCY=2 \
    REMOTION_TIMEOUT=1500

CMD ["sh", "-c", "python -u \"${BOT_ENTRY:-reelbot.py}\""]
