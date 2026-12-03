FROM python:3.12-slim

WORKDIR /app/mailserver

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/*

COPY mailserver/ ./

ENV PYTHONUNBUFFERED=1

EXPOSE 2525

CMD ["python", "server.py"]
