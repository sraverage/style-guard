FROM python:3.12-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends openssl ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app
COPY scripts/ /app/scripts/

ENV PYTHONPATH=/app/scripts \
    PYTHONUNBUFFERED=1 \
    PORT=8080

USER appuser
EXPOSE 8080

CMD ["python3", "-m", "github_app.servidor"]
