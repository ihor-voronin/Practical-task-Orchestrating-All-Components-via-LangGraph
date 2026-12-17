FROM python:3.12-slim

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    PARKING_DATA_DIR=/app/data \
    PARKING_SQLITE_PATH=/app/var/parking.db \
    PARKING_ADMIN_DB_PATH=/app/var/admin.db \
    PARKING_RECORDS_FILE=/app/var/confirmed_reservations.txt

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && python -m spacy download en_core_web_md

COPY data ./data

RUN useradd --create-home bot && mkdir -p /app/var && chown -R bot /app
USER bot

# admin-api and records-server
EXPOSE 8000 8001

ENTRYPOINT ["parking-bot"]
CMD ["chat"]
