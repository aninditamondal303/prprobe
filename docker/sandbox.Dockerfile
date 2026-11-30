# Image used to analyse UNTRUSTED pull-request code.
# Built from the pinned PRobe action source (trusted), then run with --network none,
# a read-only root filesystem, no capabilities and as an unprivileged user.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/prprobe
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[sandbox]" "pytest==9.1.1"

COPY docker/install_pr_deps.sh /usr/local/bin/install_pr_deps
RUN chmod 0755 /usr/local/bin/install_pr_deps \
    && useradd --create-home --uid 10001 sandbox

USER 10001
WORKDIR /work
ENTRYPOINT []
