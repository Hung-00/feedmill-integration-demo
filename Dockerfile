FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src
COPY data/ ./data
COPY tests/ ./tests
COPY pytest.ini .

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION} \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

# Lệnh mặc định = integration worker; các service khác override trong docker-compose
CMD ["python", "-m", "integration.worker"]
