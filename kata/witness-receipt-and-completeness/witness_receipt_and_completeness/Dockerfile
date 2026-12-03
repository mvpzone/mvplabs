FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    KATA=fixed

WORKDIR /app

RUN pip install --no-cache-dir \
      "google-adk[gcp]>=2.15.1,<3" \
      "cryptography>=44"

COPY . /app/witness_receipt_and_completeness/

RUN adduser --disabled-password --gecos "" appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["sh", "-c", "exec adk api_server --host 0.0.0.0 --port ${PORT:-8080} --session_service_uri memory:// --artifact_service_uri memory:// --memory_service_uri memory:// /app"]
