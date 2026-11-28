FROM python:3.12-slim

# FFmpeg потрібен для аніматика, склейки та Shorts
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /code
COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY backend ./backend
ENV PYTHONPATH=/code/backend
WORKDIR /code/backend
