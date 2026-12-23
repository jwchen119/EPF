# Python 3.9 reached end of life in October 2025 and its image is no longer
# rebuilt; the Cython module that tied the server to it is gone (epf/dither.py)
FROM python:3.12-slim

# Security updates the base image may not carry yet, above all the list of
# trusted certificate authorities (ca-certificates): until it was updated, the
# system store still trusted the eMudhra intermediates compromised in October 2026
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy project files
COPY . /app/

# Install Python dependencies, with pip brought up to date first: the base
# image still ships pip 25.0.1, which has published flaws in how it unpacks
# packages (fixed by 26.2)
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Exposed Flask port
EXPOSE 5000

# Environment variables. Declared here so that they are listed, with these
# defaults, wherever a container is set up from the image (Synology Container
# Manager shows them), and are not forgotten.
# IMMICH API KEY
ENV IMMICH_API_KEY="your-api-key"
# The server's port: "auto" takes 5000, the port Docker maps on a bridge
# network, or the first free one from 15001 when something already listens on
# 5000 (host networking on a Synology, whose DSM uses it). A number fixes it.
ENV EPF_PORT=auto
# Quiet hours and the wake-up schedule run on local time: set your own zone,
# e.g. Asia/Taipei, or choose one on the settings page, which takes its place
ENV TZ=Etc/UTC
ENV PATH=/home/app/.local/bin:$PATH

# Default command
CMD ["python", "app.py"]