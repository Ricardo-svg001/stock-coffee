FROM python:3.12.7-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_ROOT=/app/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x scripts/seed_volume.sh \
    && mkdir -p /app/data/tw /app/data/us

EXPOSE 8080
CMD sh scripts/seed_volume.sh && gunicorn account_bootstrap:app --workers 1 --threads 8 --timeout 1800 --bind 0.0.0.0:${PORT:-8080}