# syntax=docker/dockerfile:1
# Unprivileged NGINX image: runs as non-root and listens on 8080.
FROM nginxinc/nginx-unprivileged:1.30-alpine
LABEL org.opencontainers.image.title="phoenix-web"
# The upstream tag lags behind Alpine security updates (Trivy: ~100 fixable
# HIGH/CRITICAL CVEs in nginx, openssl, curl, libxml2...). Patch at build time,
# then drop back to the unprivileged nginx user (uid 101).
USER root
RUN apk upgrade --no-cache
USER 101
COPY index.html /usr/share/nginx/html/index.html
COPY default.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
