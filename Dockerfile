# syntax=docker/dockerfile:1
# python:3.12-slim はマルチアーキテクチャ（linux/arm64, linux/amd64）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 非rootユーザー
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# 依存のみ先に入れてキャッシュを効かせる（認証情報はイメージに含めない）
COPY pyproject.toml ./
RUN python - <<'PY' > /tmp/requirements.txt
import tomllib
d = tomllib.load(open("pyproject.toml", "rb"))["project"]
print("\n".join(d["dependencies"] + d["optional-dependencies"]["dev"]))
PY
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY --chown=app:app app ./app
COPY --chown=app:app collection ./collection
COPY --chown=app:app scripts ./scripts
COPY --chown=app:app config ./config
COPY --chown=app:app tests ./tests

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
