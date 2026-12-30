FROM python:3.13-slim

# Cài đặt uv nhanh, cố định môi trường từ uv.lock
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Copy lockfile trước để tận dụng Docker layer cache khi chỉ sửa code
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy mã nguồn (bao gồm src/app/static/index.html và logo.png)
COPY src/ ./src/

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# Lắng nghe trên 0.0.0.0 và đọc biến $PORT do Render/Railway tự cấp (mặc định 8000)
CMD ["sh", "-c", "uv run --no-sync uvicorn src.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
