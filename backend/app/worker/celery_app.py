"""Черга довгих задач (Конституція, ст. 7): генерація, FFmpeg-рендери, завантаження на YouTube."""

from celery import Celery

from app.config import get_settings

_s = get_settings()

celery_app = Celery("kazkar", broker=_s.redis_url, backend=_s.redis_url, include=["app.worker.tasks"])
celery_app.conf.update(task_track_started=True, task_acks_late=True, worker_prefetch_multiplier=1)
