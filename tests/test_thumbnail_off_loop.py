"""
썸네일·업로드 확인이 이벤트 루프를 막지 않음 (#142)

대량 업로드 때 confirm 의 S3 검증(head/get)과 썸네일 작업(get·read·put)이
루프 스레드에서 동기로 돌아 /health 까지 멈췄다. 전용 풀·세마포어로 분리해야 한다.
"""

import asyncio
import importlib
import io
import threading
import time
import uuid
from contextlib import suppress
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import BackgroundTasks, HTTPException
from PIL import Image

from app.config.settings import settings
from app.routers.events import photos
from app.routers.events.photos import (
    ConfirmUploadItem,
    ConfirmUploadsRequest,
    confirm_direct_uploads,
    generate_thumbnails_from_s3,
)
from app.routers.media.upload import _generate_thumbnails_background
from app.services.s3_service import S3Service
from app.utils.image_optimizer import ImageOptimizer

pytestmark = pytest.mark.unit

EVENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000142")


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 10, 10)).save(buffer, format="JPEG")
    return buffer.getvalue()


JPEG = _jpeg()


@pytest.fixture(autouse=True)
def _reset_runtime() -> Iterator[None]:
    """풀·세마포어는 지연 생성 → 테스트마다 새 루프에서 다시 만들게 리셋"""
    try:
        runtime: Any = importlib.import_module("app.services.thumbnail_jobs")
    except ImportError:
        runtime = None
    if runtime is not None:
        runtime.reset_thumbnail_runtime()
    yield
    if runtime is not None:
        runtime.reset_thumbnail_runtime()


class _SlowS3:
    """time.sleep 으로 느린 S3 흉내. 호출 스레드·동시 실행 수 기록"""

    def __init__(self, delay: float = 0.0, body: bytes = JPEG) -> None:
        self.delay = delay
        self.body = body
        self.threads: dict[str, int] = {}
        self.put_keys: list[str] = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def _enter(self) -> None:
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)

    def _leave(self) -> None:
        with self._lock:
            self.active -= 1

    def head_object(self, **_: Any) -> dict[str, Any]:
        self.threads["head"] = threading.get_ident()
        time.sleep(self.delay)
        return {"ContentLength": len(self.body)}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.threads["get"] = threading.get_ident()
        time.sleep(self.delay)
        body = MagicMock()

        def read() -> bytes:
            self.threads["read"] = threading.get_ident()
            time.sleep(self.delay)
            return self.body

        body.read.side_effect = read
        return {"Body": body}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.threads["put"] = threading.get_ident()
        time.sleep(self.delay)
        self.put_keys.append(kwargs["Key"])
        return {}

    def delete_object(self, **_: Any) -> dict[str, Any]:
        self.threads["delete"] = threading.get_ident()
        time.sleep(self.delay)
        return {}


def _service(fake: _SlowS3) -> S3Service:
    service = S3Service.__new__(S3Service)
    service.settings = SimpleNamespace(AWS_S3_BUCKET="bucket")  # type: ignore[assignment]
    service.bucket_name = "bucket"
    service.region = "ap-northeast-2"
    service.s3_client = fake
    return service


def _confirm_body(count: int) -> ConfirmUploadsRequest:
    uploads = []
    for i in range(count):
        upload_id = f"u{i}"
        uploads.append(
            ConfirmUploadItem(
                upload_id=upload_id,
                file_key=f"events/{EVENT_ID}/originals/{upload_id}/p{i}.jpg",
                original_filename=f"p{i}.jpg",
                content_type="image/jpeg",
                file_size=len(JPEG),
            )
        )
    return ConfirmUploadsRequest(uploads=uploads)


@pytest.fixture(autouse=True)
def _allow_upload(monkeypatch: pytest.MonkeyPatch) -> None:
    # 결제 가드(이용 종료 후 업로드 차단)는 test_billing_db_plan_access 에서 검증
    monkeypatch.setattr(photos, "ensure_upload_allowed", lambda *a, **k: None)


def _db() -> MagicMock:
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = object()
    return db


async def _confirm(
    service: S3Service, count: int, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    return await confirm_direct_uploads(
        event_id=EVENT_ID,
        background_tasks=background_tasks,
        body=_confirm_body(count),
        request=SimpleNamespace(headers={}, client=None),  # type: ignore[arg-type]
        db=_db(),
        current_user={"id": uuid.uuid4(), "email": "owner@example.com"},
        s3_service=service,
    )


# (a) 썸네일 작업 중에도 루프가 돈다
async def test_thumbnail_job_does_not_block_heartbeat() -> None:
    fake = _SlowS3(delay=0.15)
    service = _service(fake)
    done: dict[str, float] = {}

    async def heartbeat() -> None:
        for _ in range(5):
            await asyncio.sleep(0.02)
        done["heartbeat"] = time.monotonic()

    async def job() -> None:
        await generate_thumbnails_from_s3(
            f"events/{EVENT_ID}/originals/u1/a.jpg", "u1", EVENT_ID, {}, service
        )
        done["job"] = time.monotonic()

    await asyncio.gather(job(), heartbeat())
    assert fake.put_keys == [f"events/{EVENT_ID}/thumbnails/u1.webp"]
    loop_thread = threading.get_ident()
    assert loop_thread not in {fake.threads[k] for k in ("get", "read", "put")}
    assert done["heartbeat"] < done["job"]


# (b) confirm 의 원본 검증이 루프를 막지 않는다
async def test_confirm_verification_does_not_block_heartbeat() -> None:
    fake = _SlowS3(delay=0.05)
    service = _service(fake)
    gaps: list[float] = []
    finished = asyncio.Event()

    async def heartbeat() -> None:
        last = time.monotonic()
        while not finished.is_set():
            await asyncio.sleep(0.02)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    async def confirm() -> dict[str, Any]:
        try:
            return await _confirm(service, 20, BackgroundTasks())
        finally:
            finished.set()

    result, _ = await asyncio.gather(confirm(), heartbeat())
    assert result["confirmed"] == 20
    assert fake.threads["head"] != threading.get_ident()
    assert max(gaps) < 0.5


# (c) 동시 썸네일 작업 수 ≤ THUMBNAIL_CONCURRENCY (기본 1)
async def test_thumbnail_jobs_respect_concurrency_limit() -> None:
    fake = _SlowS3(delay=0.0)
    service = _service(fake)
    real_get, real_put = fake.get_object, fake.put_object

    def get_object(**kwargs: Any) -> dict[str, Any]:
        fake._enter()
        time.sleep(0.02)
        return real_get(**kwargs)

    def put_object(**kwargs: Any) -> dict[str, Any]:
        try:
            return real_put(**kwargs)
        finally:
            fake._leave()

    fake.get_object = get_object  # type: ignore[method-assign]
    fake.put_object = put_object  # type: ignore[method-assign]

    await asyncio.gather(
        *(
            generate_thumbnails_from_s3(
                f"events/{EVENT_ID}/originals/u{i}/a.jpg",
                f"u{i}",
                EVENT_ID,
                {},
                service,
            )
            for i in range(10)
        )
    )
    assert len(fake.put_keys) == 10
    assert fake.max_active <= getattr(settings, "THUMBNAIL_CONCURRENCY", 1) == 1


# (d) 최적화 실패 시 썸네일 키에 아무것도 올리지 않는다 (원본 업로드 금지)
async def test_optimize_failure_uploads_nothing() -> None:
    fake = _SlowS3(body=b"not an image")
    service = _service(fake)
    await generate_thumbnails_from_s3(
        f"events/{EVENT_ID}/originals/u1/a.jpg", "u1", EVENT_ID, {}, service
    )
    assert fake.put_keys == []


async def test_optimize_thumbnail_image_raises_on_failure() -> None:
    with pytest.raises(Exception):
        await ImageOptimizer.optimize_thumbnail_image(b"not an image")


# (e) THUMBNAIL_CONCURRENCY=0 → confirm 이 썸네일 작업을 예약하지 않는다
async def test_zero_concurrency_schedules_no_thumbnails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "THUMBNAIL_CONCURRENCY", 0, raising=False)
    background_tasks = BackgroundTasks()
    result = await _confirm(_service(_SlowS3()), 5, background_tasks)
    assert result["confirmed"] == 5
    assert len(background_tasks.tasks) == 0


async def test_default_concurrency_schedules_thumbnails() -> None:
    background_tasks = BackgroundTasks()
    result = await _confirm(_service(_SlowS3()), 3, background_tasks)
    assert result["confirmed"] == 3
    assert len(background_tasks.tasks) == 3


# (f) 호출부별 최적화 실패 처리 — 업로드 없음
def _broken_optimize() -> Any:
    return patch.object(
        ImageOptimizer,
        "_optimize_thumbnail_sync",
        side_effect=OSError("broken image"),
    )


async def test_confirm_thumbnail_caller_skips_upload_on_failure() -> None:
    """photos.py confirm 썸네일 경로 (generate_thumbnails_from_s3)"""
    fake = _SlowS3()
    with _broken_optimize():
        await generate_thumbnails_from_s3(
            f"events/{EVENT_ID}/originals/u1/a.jpg", "u1", EVENT_ID, {}, _service(fake)
        )
    assert fake.put_keys == []


async def test_on_demand_thumbnail_skips_upload_on_failure() -> None:
    """photos.py get_optimized_image 레거시 온디맨드 생성"""

    class NoSuchKey(Exception):
        pass

    s3 = MagicMock()
    s3.exceptions.NoSuchKey = NoSuchKey
    s3.get_object.side_effect = [NoSuchKey(), {"Body": io.BytesIO(JPEG)}]
    service = MagicMock()
    service.s3_client = s3
    service.upload_file_content = AsyncMock()
    with _broken_optimize(), pytest.raises(HTTPException):
        await photos.get_optimized_image(
            event_id=EVENT_ID,
            filename="u1.jpg",
            size="thumbnail",
            db=_db(),
            current_user={"id": uuid.uuid4()},
            s3_service=service,
        )
    service.upload_file_content.assert_not_awaited()


async def test_regenerate_thumbnails_skips_upload_on_failure() -> None:
    """photos.py regenerate_thumbnails"""
    db = _db()
    log = SimpleNamespace(
        upload_id="u1", file_key="events/x/originals/u1/a.jpg", original_filename="a"
    )
    db.execute.return_value.scalars.return_value.all.return_value = [log]
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": io.BytesIO(JPEG)}
    service = MagicMock()
    service.s3_client = s3
    service.upload_file_content = AsyncMock()
    with _broken_optimize():
        result = await photos.regenerate_thumbnails(
            event_id=EVENT_ID,
            force=True,
            db=db,
            current_user={"id": uuid.uuid4()},
            s3_service=service,
        )
    assert result["failed"] == 1
    service.upload_file_content.assert_not_awaited()


async def test_media_upload_thumbnail_skips_upload_on_failure() -> None:
    """routers/media/upload.py multipart 썸네일 백그라운드"""
    service = AsyncMock()
    with _broken_optimize(), suppress(Exception):
        await _generate_thumbnails_background(JPEG, "u1.jpg", "event-id", {}, service)
    service.upload_file_content.assert_not_awaited()
