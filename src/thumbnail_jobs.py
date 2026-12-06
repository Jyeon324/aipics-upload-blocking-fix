"""
업로드 검증·썸네일 작업 런타임 (#142)

- 전용 스레드 풀 2개: confirm 원본 검증(4), 썸네일 원본 다운로드(2). 기본 풀과 분리
- 세마포어: 썸네일 다운로드~업로드 전체를 THUMBNAIL_CONCURRENCY 개로 제한
- 모두 지연 생성(최초 사용 시 현재 루프에서). 테스트는 reset_thumbnail_runtime()으로 초기화
"""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Optional

from ..config.settings import settings

thumb_logger = logging.getLogger("app.thumb")

PROGRESS_EVERY = 50
SLOW_JOB_SECONDS = 10.0
SLOW_WARNING_INTERVAL = 60.0

_verify_executor: Optional[ThreadPoolExecutor] = None
_thumbnail_executor: Optional[ThreadPoolExecutor] = None
_semaphore: Optional[asyncio.Semaphore] = None
_stats = {"processed": 0, "pending": 0, "failed": 0}
_last_slow_warning = 0.0


def thumbnail_concurrency() -> int:
    return settings.THUMBNAIL_CONCURRENCY


def verify_executor() -> ThreadPoolExecutor:
    global _verify_executor
    if _verify_executor is None:
        _verify_executor = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="upload-verify"
        )
    return _verify_executor


def thumbnail_executor() -> ThreadPoolExecutor:
    global _thumbnail_executor
    if _thumbnail_executor is None:
        _thumbnail_executor = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="thumbnail"
        )
    return _thumbnail_executor


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        # 0 은 호출부에서 예약 자체를 건너뜀. 여기서 0 이면 영원히 대기하므로 최소 1
        _semaphore = asyncio.Semaphore(max(1, thumbnail_concurrency()))
    return _semaphore


def reset_thumbnail_runtime() -> None:
    """테스트용: 풀·세마포어·카운터 초기화"""
    global _verify_executor, _thumbnail_executor, _semaphore, _last_slow_warning
    for executor in (_verify_executor, _thumbnail_executor):
        if executor is not None:
            executor.shutdown(wait=False)
    _verify_executor = None
    _thumbnail_executor = None
    _semaphore = None
    _last_slow_warning = 0.0
    _stats.update(processed=0, pending=0, failed=0)


@dataclass
class ThumbnailJob:
    event_id: str
    upload_id: str
    stage: str = "download"


@asynccontextmanager
async def thumbnail_job(
    event_id: object, upload_id: str
) -> AsyncIterator[ThumbnailJob]:
    """세마포어 안에서 썸네일 작업 실행. 실패는 단계와 함께 WARNING 1줄 후 삼킴"""
    global _last_slow_warning
    job = ThumbnailJob(event_id=str(event_id), upload_id=upload_id)
    _stats["pending"] += 1
    try:
        async with _get_semaphore():
            started = time.monotonic()
            try:
                yield job
            except Exception as e:
                _stats["failed"] += 1
                thumb_logger.warning(
                    "thumbnail failed event_id=%s upload_id=%s stage=%s error=%r",
                    job.event_id,
                    job.upload_id,
                    job.stage,
                    e,
                )
            elapsed = time.monotonic() - started
            if (
                elapsed > SLOW_JOB_SECONDS
                and time.monotonic() - _last_slow_warning > SLOW_WARNING_INTERVAL
            ):
                _last_slow_warning = time.monotonic()
                thumb_logger.warning(
                    "thumbnail slow event_id=%s upload_id=%s seconds=%.1f",
                    job.event_id,
                    job.upload_id,
                    elapsed,
                )
    finally:
        _stats["pending"] -= 1
        _stats["processed"] += 1
        if _stats["processed"] % PROGRESS_EVERY == 0:
            thumb_logger.info(
                "thumbnail progress processed=%d pending=%d failed=%d",
                _stats["processed"],
                _stats["pending"],
                _stats["failed"],
            )
