FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    KATA=fixed \
    PORT=8080

WORKDIR /app

RUN pip install --no-cache-dir "google-adk>=2.15.1,<3"

COPY __init__.py clock.py models.py servers.py phases.py flows.py agent.py /app/credential_escrow_proxy/
COPY broken /app/credential_escrow_proxy/broken
COPY fixed /app/credential_escrow_proxy/fixed
COPY apps /app/credential_escrow_proxy/apps

EXPOSE 8080

CMD ["sh", "-c", "exec adk api_server --host 0.0.0.0 --port ${PORT:-8080} --session_service_uri memory:// --artifact_service_uri memory:// --memory_service_uri memory:// /app/credential_escrow_proxy/apps"]
