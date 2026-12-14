# 公開用（Render など）のイメージ。画面をビルドし、API サーバーから画面も配信する。
# 公開デモでは AI を呼ばない（AI_MODE=demo）。API キーは入れない。

# ---- 1. 画面（React）をビルドする
FROM node:26-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- 2. API サーバー（FastAPI）
FROM python:3.15-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AI_MODE=demo \
    PUBLIC_DEMO=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ backend/
COPY --from=frontend /app/frontend/dist frontend/dist

# 管理者権限なしで動かす。data/ は議事録などの保存先（再起動で消える）
RUN useradd --create-home app && mkdir data && chown app data
USER app

# Render は待ち受けるポートを PORT で渡す
CMD ["sh", "-c", "uvicorn backend.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
