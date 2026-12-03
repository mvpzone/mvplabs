FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    KATA=fixed \
    PORT=8080

WORKDIR /app

RUN pip install --no-cache-dir "google-adk>=2.15.1,<3"

COPY . /app/lethal_trifecta_trigger/

EXPOSE 8080

CMD ["sh", "-c", "adk api_server --no_use_local_storage --host 0.0.0.0 --port ${PORT:-8080} /app"]
