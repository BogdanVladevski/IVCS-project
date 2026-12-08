# syntax=docker/dockerfile:1
# Multi-stage build: dependencies are installed in a builder stage so the final
# image carries no compiler, pip cache or build tooling.
ARG BASE_IMAGE=python:3.12-slim

FROM ${BASE_IMAGE} AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM ${BASE_IMAGE}
LABEL org.opencontainers.image.title="phoenix-api" \
      org.opencontainers.image.description="Operation Phoenix - small-business shop API"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
COPY --from=builder /install /usr/local
WORKDIR /app
COPY app.py .
# Run as an unprivileged user (container hardening, Week 11)
RUN useradd --system --uid 10001 --no-create-home phoenix
USER 10001
EXPOSE 8000
# Docker-level liveness check: tier-0 detection that feeds the responder.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]
CMD ["python", "app.py"]
