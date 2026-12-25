ARG BUILD_FROM=alpine:3.21
FROM ${BUILD_FROM}

RUN apk add --no-cache python3 tzdata ca-certificates

COPY config.yaml /app/config.yaml
COPY app /app

ENTRYPOINT []
CMD ["python3", "/app/main.py"]
