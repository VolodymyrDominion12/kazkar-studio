FROM python:3.12-slim

# FFmpeg потрібен для аніматика, склейки та Shorts; DejaVu — кирилиця в субтитрах Shorts (libass)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /code
COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY backend ./backend
ENV PYTHONPATH=/code/backend
WORKDIR /code/backend
