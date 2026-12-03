FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    KATA=fixed \
    KATA_MODE=cloud \
    PORT=8080

WORKDIR /app

RUN pip install --no-cache-dir \
    "google-adk>=2.15.1,<3" \
    "cryptography>=44"

COPY __init__.py clock.py models.py idp.py clients.py phases.py flows.py agent.py run_local.py /app/delegated_query/
COPY broken /app/delegated_query/broken
COPY fixed /app/delegated_query/fixed
COPY apps /app/delegated_query/apps

EXPOSE 8080

CMD ["sh", "-c", "exec adk api_server --host 0.0.0.0 --port ${PORT:-8080} --session_service_uri memory:// --artifact_service_uri memory:// --memory_service_uri memory:// /app/delegated_query/apps"]
