# Minimal isolated sandbox for offline verification of a generated Python integration package.
# Built into a disposable image with NO host bind mounts and run with --network none.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install httpx once at image build time (no network access at container runtime)
RUN pip install --no-cache-dir "httpx>=0.27,<1.0"

# Create dedicated unprivileged non-root user and group (no login shell)
RUN groupadd --gid 10001 runner \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin runner

WORKDIR /app

# Copy the offline checker and staged generated package read-only (owned by root)
COPY check_package.py /app/check_package.py
COPY package/ /app/package/
RUN chmod -R a=rX /app/check_package.py /app/package

USER 10001:10001

ENTRYPOINT ["python", "/app/check_package.py"]
