FROM python:3.12-slim

WORKDIR /app/client
COPY client/client.py .
COPY tools/ /app/tools/

ENV MINIMAIL_HOST=mailserver \
    MINIMAIL_PORT=2525 \
    MINIMAIL_DOWNLOAD_DIR=/data/received

ENTRYPOINT ["python", "client.py"]
