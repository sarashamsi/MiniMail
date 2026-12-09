FROM python:3.12-slim

WORKDIR /app
COPY nameserver/ /app/nameserver/
COPY zones.txt /app/zones.txt

ENV DNS_HOST=0.0.0.0
ENV DNS_PORT=53
ENV ZONES_PATH=/app/zones.txt

EXPOSE 53/udp

CMD ["python", "/app/nameserver/server.py"]
