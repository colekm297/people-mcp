FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    PEOPLE_ANALYTICS_PUBLIC_MODE=1 \
    PEOPLE_ANALYTICS_DB=/app/data/analytics.duckdb \
    PEOPLE_ANALYTICS_STATE_DB=/tmp/analytics_app.sqlite \
    PEOPLE_ANALYTICS_AUDIT=/tmp/analytics_audit.jsonl \
    PEOPLE_ANALYTICS_MONTHLY_CAP_USD=5.00 \
    PEOPLE_ANALYTICS_BUDGET_GCS_URI=gs://federal-brief-state-322973044211/budget \
    PEOPLE_ANALYTICS_RATE_LIMIT_PER_MIN=8 \
    PEOPLE_ANALYTICS_RATE_LIMIT_PER_HOUR=30

WORKDIR /app

COPY pyproject.toml README.md ./
COPY people_mcp ./people_mcp
COPY data/analytics.duckdb ./data/analytics.duckdb

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir ".[analytics]"

# The image checks itself as it is made. One miss, one false alarm or a stale database and there is no image to deploy.
RUN python -m people_mcp.proof selftest

EXPOSE 8080

CMD ["sh", "-c", "uvicorn --factory people_mcp.analytics.web_server:create_app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*' --log-level warning"]
