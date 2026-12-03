FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/agents

WORKDIR /app

RUN pip install --no-cache-dir \
    "google-adk>=2.15.1,<3" \
    "httpx>=0.27"

COPY . /app/agents/stock_auth_manager_escrow/

EXPOSE 8080

CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT:-8080} --session_service_uri memory:// /app/agents"]
