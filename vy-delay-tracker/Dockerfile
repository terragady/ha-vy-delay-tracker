ARG BUILD_FROM=alpine:3.21
FROM ${BUILD_FROM}

RUN apk add --no-cache python3 tzdata ca-certificates

COPY app /app

CMD ["python3", "/app/main.py"]
