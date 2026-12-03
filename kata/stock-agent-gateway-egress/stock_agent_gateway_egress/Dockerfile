FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    "google-adk>=2.15.1,<3" \
    "httpx>=0.27"

COPY . /app/agents/stock_agent_gateway_egress/
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

EXPOSE 8080

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["sh", "-c", "adk api_server --host 0.0.0.0 --port ${PORT:-8080} --session_service_uri memory:// /app/agents"]
