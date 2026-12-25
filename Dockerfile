FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src
COPY data/ ./data
COPY tests/ ./tests
COPY pytest.ini .

# Chạy bằng user thường thay vì root (hardening cơ bản). ETL cần quyền ghi vào data/rejects.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app && chown -R app:app /app/data
USER app

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION} \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

# Lệnh mặc định = integration worker; các service khác override trong docker-compose / ECS
CMD ["python", "-m", "integration.worker"]
