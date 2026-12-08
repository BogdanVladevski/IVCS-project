# Docker Bench for Security with a CURRENT Docker CLI.
# The official image docker/docker-bench-security ships Docker 18.06 (API 1.38),
# which Docker Engine 29+ rejects (minimum API 1.44). This image runs the same
# upstream script, pinned to a release tag, on top of the official docker CLI image.
FROM docker:29-cli
ARG BENCH_VERSION=v1.6.1
RUN apk add --no-cache bash git procps iproute2 \
 && git clone --depth 1 --branch "${BENCH_VERSION}" https://github.com/docker/docker-bench-security.git /bench \
 && rm -rf /bench/.git \
 && apk del git
WORKDIR /bench
ENTRYPOINT ["bash", "/bench/docker-bench-security.sh"]
