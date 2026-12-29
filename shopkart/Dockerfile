FROM python:3.10-slim AS base
WORKDIR /srv
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY app/__init__.py app/common.py app/metrics.py app/
USER 10001
ENV PYTHONDONTWRITEBYTECODE=1
FROM base AS payment
COPY payment_service payment_service
CMD ["python","-m","payment_service.main"]

FROM base AS v1
COPY app app
COPY alembic.ini .
COPY migrations migrations
CMD ["sh","-c","alembic upgrade head && exec python -m app.main"]

FROM v1 AS v2
COPY releases/v2/release.py app/release.py

# Default builds always use the healthy release.
FROM v1 AS stable
