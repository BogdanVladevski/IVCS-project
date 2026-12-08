# syntax=docker/dockerfile:1
ARG BASE_IMAGE=python:3.12-slim

FROM ${BASE_IMAGE} AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM ${BASE_IMAGE}
LABEL org.opencontainers.image.title="phoenix-responder" \
      org.opencontainers.image.description="Operation Phoenix closed-loop incident responder"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=9095 PHOENIX_CONFIG=/etc/phoenix/phoenix.yml
COPY --from=builder /install /usr/local
WORKDIR /opt/responder
COPY phoenix/ phoenix/
COPY phoenix.yml /etc/phoenix/phoenix.yml
RUN useradd --system --uid 10002 --no-create-home phoenix && mkdir -p /reports && chown 10002 /reports
USER 10002
EXPOSE 9095
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9095/health', timeout=2).status == 200 else 1)"]
CMD ["python", "-m", "phoenix.server"]
