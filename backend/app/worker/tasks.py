import subprocess

from app.worker.celery_app import celery_app


@celery_app.task(name="system.ping")
def ping() -> str:
    return "pong"


@celery_app.task(name="system.ffmpeg_version")
def ffmpeg_version() -> str:
    """Перевірка, що FFmpeg доступний у контейнері worker (потрібен для spec 005/007/008)."""
    out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=False)
    return out.stdout.splitlines()[0] if out.stdout else out.stderr


# Далі за специфікаціями:
#   voice.synthesize_episode   (003)
#   storyboard.generate_frames (005)
#   storyboard.render_animatic (005)
#   generation.run_take        (006)
#   assembly.render_final      (007)
#   shorts.render_short        (008)
#   publishing.upload_youtube  (009)
