# syntax=docker/dockerfile:1
# Unprivileged NGINX image: runs as non-root and listens on 8080.
FROM nginxinc/nginx-unprivileged:1.27-alpine
LABEL org.opencontainers.image.title="phoenix-web"
COPY index.html /usr/share/nginx/html/index.html
COPY default.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
