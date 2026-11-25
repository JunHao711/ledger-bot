FROM python:3.12-slim

# UTF-8 so the emoji in log/print lines never crash; unbuffered so `docker logs` is live.
ENV PYTHONUTF8=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Only what the bot needs at runtime (no tests, no docs, no secrets).
COPY main.py config.py ./
COPY bot ./bot
COPY core ./core
COPY migrations ./migrations
COPY web ./web

# uid 1000 = the default "ubuntu" user on the server, so the ./logs folder we mount stays writable.
RUN useradd -u 1000 -m app && mkdir -p /app/logs && chown app /app/logs
USER app

CMD ["python", "main.py"]
