<h1 align="center">$\bf{\large{\color{#6580DD} AIPICS \ Upload \ Server }}$</h1>

[AIPICS](https://aipics.im/)는 행사 참가자가 셀카로 자기 얼굴이 나온 사진을 찾아 받는 서비스입니다. 저는 이 서비스의 백엔드와 AWS 운영을 맡고 있습니다. <br>
이 저장소는 회사 저장소 중 **제가 작성한 업로드 장애 수정 부분만** 대표님 허락을 받아 발췌한 것입니다. 나머지 코드와 설정이 없어 단독으로 실행되지는 않습니다.

## 개발 환경
### Language
![Python](https://img.shields.io/badge/python-3670A0?style=for-the-badge&logo=python&logoColor=ffdd54)
### Framework & Runtime
![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=for-the-badge&logo=fastapi)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-D71F00?style=for-the-badge&logo=sqlalchemy&logoColor=white)
### Database & Storage
![PostgreSQL](https://img.shields.io/badge/postgresql-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![Amazon S3](https://img.shields.io/badge/Amazon%20S3-569A31?style=for-the-badge&logo=amazons3&logoColor=white)
### Infra
![Amazon ECS](https://img.shields.io/badge/Amazon%20ECS-FF9900?style=for-the-badge&logo=amazonecs&logoColor=white)
![Amazon CloudFront](https://img.shields.io/badge/Amazon%20CloudFront-8C4FFF?style=for-the-badge&logo=amazonwebservices&logoColor=white)
![Terraform](https://img.shields.io/badge/terraform-%235835CC.svg?style=for-the-badge&logo=terraform&logoColor=white)
### DevOps & CI/CD
![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white)

<hr>

## Key Dependencies and Features

### 1. 업로드 확인 전용 스레드 풀
- 업로드 확인 요청이 S3 원본을 동기 boto3로 차례차례 조회하던 코드를 전용 스레드 풀(4개)로 옮김
- 사진 여러 장의 확인을 `asyncio.gather`로 병렬 실행
- 확인이 도는 동안에도 이벤트 루프가 비어 있어 갤러리와 헬스체크가 바로 응답

### 2. 썸네일 작업 분리와 동시 실행 수 제한
- 썸네일 원본 다운로드는 업로드 확인과 다른 전용 스레드 풀(2개)에서 실행
- 다운로드, 변환, 업로드 전체를 세마포어로 묶어 동시에 도는 작업 수를 `THUMBNAIL_CONCURRENCY`개로 제한
- 사진을 한꺼번에 올려도 썸네일 작업이 서버 자원을 모두 차지하지 않음

### 3. 긴급 차단 스위치
- `THUMBNAIL_CONCURRENCY=0`이면 서버 썸네일 작업을 예약하지 않음
- 코드 배포 없이 설정값 하나로 끌 수 있어, 행사 중 문제가 생기면 바로 대응 가능

### 4. 단계별 실패 기록
- 썸네일 작업마다 현재 단계(`download`, `optimize`, `upload`)를 기록하고, 실패하면 단계와 함께 로그 한 줄을 남김
- 10초 넘게 걸린 작업은 느린 작업 경고로 따로 남김
- 변환에 실패하면 아무것도 올리지 않아, 원본이 썸네일 자리에 잘못 올라가지 않음

### 5. 재현 테스트
- `time.sleep`으로 느린 S3를 흉내 내고, 작업이 도는 동안 이벤트 루프의 heartbeat가 멈추지 않는지 확인
- 수정 전에는 실패하고 수정 뒤에는 통과하는 것으로 고친 범위를 확인

<hr>

## 아키텍처
### 소프트웨어 아키텍처
![AIPICS 소프트웨어 아키텍처 (C4 컨테이너 다이어그램)](docs/images/container-diagram.png)

AIPICS는 웹 앱, API 서버, AI 추론 작업, 파일 저장소, 데이터베이스로 나뉩니다. <br>
행사 주최 측과 참가자는 웹 앱을 쓰고, 웹 앱은 API 서버를 호출합니다. <br>
사진 원본은 API 서버를 거치지 않고 브라우저에서 S3로 바로 올라가며, API 서버는 업로드 확인과 썸네일 생성을 맡습니다. <br>
이 저장소에서 다루는 장애는 **API 서버의 업로드 확인과 썸네일 생성**에서 일어났습니다.

| 컨테이너 | 기술 | 역할 |
| --- | --- | --- |
| **웹 앱** | Next.js (S3 정적 파일, CloudFront) | 행사 관리, 사진 업로드, 갤러리 화면 |
| **API 서버** | Python, FastAPI | 업로드 URL 발급, 업로드 확인과 기록, 썸네일 생성, 그 밖의 서비스 API |
| **AI 추론 작업** | Python, ECS RunTask | 추론 작업을 따로 실행하고 결과를 API 서버로 콜백 |
| **파일 저장소** | Amazon S3 | 사진 원본과 썸네일 |
| **데이터베이스** | PostgreSQL (RDS) | 사용자, 행사, 사진 메타데이터 |

<br>

### 시스템 아키텍처
CloudFront가 웹 정적 파일과 API 요청(`/api/*`)을 나누어 전달합니다. <br>
API 서버는 두 가용 영역의 private subnet에서 ECS Fargate로 실행되고, DB는 별도 private subnet의 Multi-AZ RDS PostgreSQL과 읽기 전용 복제본으로 구성됩니다. <br>
S3, Secrets Manager, CloudWatch 같은 AWS 서비스는 VPC 엔드포인트로 연결합니다. <br>
인프라는 Terraform으로 dev와 prod를 나눠 관리하고, GitHub Actions에서 API 테스트와 웹 배포, Terraform 검사를 실행합니다. <br>
이 인프라 구조는 제가 합류하기 전에 만들어져 인수받은 것이며, 이 저장소에서 다루는 제 작업은 아래 업로드 경로의 장애 수정입니다.

![AIPICS 시스템 아키텍처 (AWS)](docs/images/system-architecture-aws.png)

| 번호 | 흐름 |
| --- | --- |
| ① | 사용자가 CloudFront로 접속 |
| ② | 웹 정적 파일은 S3에서 제공 |
| ③ | `/api/*` 요청은 Application Load Balancer로 전달 |
| ④ | ECS Fargate의 API 서버가 RDS PostgreSQL에 읽고 씀 |
| ⑤ | API 서버는 VPC 엔드포인트를 거쳐 S3, Secrets Manager, CloudWatch에 접근 |
| ⑥ | 사진 원본은 Presigned URL로 브라우저에서 S3에 직접 업로드 |
| ⑦ | AI 추론은 ECS RunTask로 별도 작업을 실행 |

<br>

### 이벤트 루프 블로킹 장애 수정
`async` 핸들러 안에서 동기 호출을 하면 이벤트 루프 하나를 쓰는 서버 전체가 멈춥니다. <br>
가벼운 요청과 헬스체크까지 함께 기다리게 되어, 인프라에서는 서버가 죽은 것처럼 보입니다. <br>

#### 장애 개요
| 항목 | 내용 |
| --- | --- |
| 상황 | 행사 당일 약 2시간 동안 사진 1,606장 업로드 |
| 증상 | 갤러리 지연, 썸네일 154장 누락, ECS가 API 서버를 두 번 교체 |
| 첫 대응 | 서버 사양 상향. 그러나 CPU 약 100%가 이어졌고 메모리는 최대 84%로 부족하지 않음 |
| 원인 | 업로드 확인 코드가 파일마다 S3를 이벤트 루프에서 동기로 차례차례 조회 |
| 제약 | 전체를 비동기로 바꾸려면 동기 DB와 S3 호출 65곳을 고쳐야 해 회귀 위험이 큼 |

#### 수정 후 업로드 확인 흐름도
![업로드 확인 시퀀스 다이어그램](docs/images/upload-sequence.png)

| 단계 | 내용 |
| --- | --- |
| 1 | 클라이언트가 S3 직접 업로드를 마친 뒤 업로드 확인을 요청 |
| 2~4 | 이벤트 루프는 사진마다 원본 확인을 검증 풀(스레드 4개)에 맡기고 `asyncio.gather`로 함께 기다림 |
| 5 | 확인된 사진의 메타데이터를 DB에 기록 |
| 6 | `THUMBNAIL_CONCURRENCY`가 0보다 크면 썸네일 작업을 백그라운드로 예약 |
| 7 | 성공과 실패 목록으로 바로 응답 |
| 8~12 | 응답 뒤 썸네일 작업이 세마포어를 얻고, 썸네일 풀(스레드 2개)에서 원본을 받아 WebP로 바꾼 뒤 S3에 올림 |


#### 1단계: 재현 환경 만들기
| 시도 | 결과 |
| --- | --- |
| 로컬 실행 | 응답이 최대 1.5초라 재현되지 않음 |
| 운영과 같은 사양 + S3 지연 주입 | 업로드 확인 중 갤러리와 헬스체크가 함께 멈추는 현상 재현 |

#### 2단계: 원인 확인
| 확인한 것 | 내용 |
| --- | --- |
| 막힌 곳 | 업로드 확인 요청 하나가 사진 100장의 S3 조회를 이벤트 루프에서 차례로 실행 |
| 영향 | 그사이 같은 서버의 갤러리 요청과 헬스체크가 모두 대기 |
| 결론 | 증상은 인프라에서 보였지만 원인은 애플리케이션 코드 |

#### 3단계: 수정 범위 정하기
| 선택지 | 판단 |
| --- | --- |
| 서버 사양 상향 | 행사 당일 시도했지만 교체가 이어짐 |
| 코드 전체 비동기 전환 | 65곳을 고쳐야 해 회귀 위험이 큼 |
| **동기 호출을 전용 스레드 풀로 이동** | 이전에 사진 목록 조회에서 같은 방식으로 고친 적이 있어 업로드 경로로 넓힘 |

<br>

#### 핵심 변경 코드
아래 코드에서 `-` 줄(빨강)은 수정 전, `+` 줄(초록)은 수정 후입니다. 전체 변경분은 [diff/upload-blocking-fix.diff](diff/upload-blocking-fix.diff)에 있습니다.

#### 업로드 확인 – 전용 검증 풀에서 병렬 실행
```diff
-originals_prefix = f"events/{event_id}/originals/"
-for upload in uploads:
-    # ... 경로 확인 생략
-    try:
-        check_uploaded_object(
-            s3_service.s3_client,
-            s3_service.bucket_name,
-            upload.file_key,
-            upload.original_filename,
-        )
+# S3 원본 검증은 동기 boto3 호출 → 전용 검증 풀에서 병렬 실행
+loop = asyncio.get_running_loop()
+verify_errors = await asyncio.gather(
+    *(
+        loop.run_in_executor(
+            verify_executor(), _verify_direct_upload, s3_service, event_id, upload
+        )
+        for upload in uploads
+    )
+)
```
- 수정 전에는 `async` 함수 안에서 동기 boto3 조회를 사진 수만큼 차례로 실행해, 그동안 이벤트 루프가 멈춤
- 사진마다 S3 확인을 전용 검증 풀(4개)에 맡겨 이벤트 루프가 기다리지 않음
- `asyncio.gather`로 여러 장을 함께 확인
- 실패한 사진은 오류 목록에 모아 응답

<br>

#### 썸네일 작업 – 세마포어와 단계 기록
```python
if thumbnail_concurrency() <= 0:
    return
async with thumbnail_job(event_id, upload_id) as job:
    loop = asyncio.get_running_loop()
    file_content = await loop.run_in_executor(
        thumbnail_executor(), _download_original, s3_service, file_key
    )
    job.stage = "optimize"
    thumbnail_content = await ImageOptimizer.optimize_thumbnail_image(file_content)
    del file_content  # 업로드 중 원본을 들고 있지 않음
    job.stage = "upload"
    await s3_service.upload_file_content(...)
```
- `THUMBNAIL_CONCURRENCY`가 0이면 바로 돌아가는 긴급 차단 스위치
- `thumbnail_job` 안에서 세마포어로 동시 실행 수를 제한
- 원본 다운로드는 전용 썸네일 풀(2개)에서 실행
- 단계마다 `job.stage`를 바꿔, 실패하면 어느 단계에서 멈췄는지 로그에 남김

<br>

#### 실패와 느린 작업 기록
```python
@asynccontextmanager
async def thumbnail_job(event_id, upload_id):
    job = ThumbnailJob(event_id=str(event_id), upload_id=upload_id)
    async with _get_semaphore():
        started = time.monotonic()
        try:
            yield job
        except Exception as e:
            thumb_logger.warning(
                "thumbnail failed event_id=%s upload_id=%s stage=%s error=%r",
                job.event_id, job.upload_id, job.stage, e,
            )
        elapsed = time.monotonic() - started
        if elapsed > SLOW_JOB_SECONDS:  # 10초
            thumb_logger.warning("thumbnail slow ...")
```
- 썸네일 실패가 업로드 확인 응답을 깨뜨리지 않도록 예외를 단계와 함께 기록하고 넘김
- 10초 넘는 작업은 1분에 한 번만 경고해 로그가 넘치지 않게 함
- 50건마다 처리, 대기, 실패 수를 남겨 진행 상황을 확인

<br>

#### 그 밖에 고친 곳
```diff
 # s3_service.py: 썸네일 업로드
-# S3에 업로드
-self.s3_client.put_object(
+# S3에 업로드 (동기 boto3 호출이라 스레드에서 실행)
+await asyncio.to_thread(
+    self.s3_client.put_object,
     Bucket=self.bucket_name,
```
- 썸네일을 S3에 올리는 동기 호출도 이벤트 루프 밖 스레드에서 실행

```diff
 # image_optimizer.py: 썸네일 변환
-try:
-    return await asyncio.to_thread(
-        ImageOptimizer._optimize_thumbnail_sync, file_content
-    )
-except Exception as e:
-    logger.error(f"썸네일 이미지 최적화 실패: {e}")
-    return file_content
+return await asyncio.to_thread(
+    ImageOptimizer._optimize_thumbnail_sync, file_content
+)
```
- 수정 전에는 변환에 실패하면 원본을 그대로 돌려줘, 원본이 썸네일 자리에 올라감
- 이제 예외를 올려 그 사진의 썸네일만 건너뜀

<br>

#### 결과
![수정 전후 이벤트 루프 구조](docs/images/event-loop-before-after.png)

같은 재현 환경에서 측정한 결과입니다.

| 항목 | 수정 전 | 수정 후 |
| --- | --- | --- |
| 업로드 중 갤러리 응답(최대) | 18.2초 | 1.18초 |
| 헬스체크 응답(최대) | 15초 이상 | 1.19초 |
| 사진 100장 업로드 확인 | 19.2초 | 4.0초 |

수정 후 사진 200장을 올려도 썸네일 누락은 없었습니다. <br>
다만 CPU 사용률 자체는 크게 줄지 않았습니다. 브라우저에서 썸네일을 만드는 작업을 후속 과제로 두고, 그 전까지는 업로드 중 배포를 하지 않는 규칙으로 운영하고 있습니다. <br>
남은 동기 코드가 더 늘지 않도록 저장소 개발 규칙 문서에 "`async def` 안에서 동기 DB, boto3 호출 금지"를 추가했습니다([docs/dev-rule.md](docs/dev-rule.md)).

<hr>

## Component & API URI Collection
### Upload Component
행사 사진 업로드와 썸네일 생성을 담당하는 컴포넌트 <br>

![Upload 컴포넌트 다이어그램](docs/images/upload-component.png)

| 파일 | 설명 |
| --- | --- |
| [src/thumbnail_jobs.py](src/thumbnail_jobs.py) | 전용 스레드 풀, 동시 실행 제한, 단계별 실패 기록 (새로 작성) |
| [tests/test_thumbnail_off_loop.py](tests/test_thumbnail_off_loop.py) | 이벤트 루프가 막히지 않는지 확인하는 재현 테스트 |
| [diff/upload-blocking-fix.diff](diff/upload-blocking-fix.diff) | 기존 업로드 확인, 썸네일 라우터를 고친 변경분 |
| [docs/dev-rule.md](docs/dev-rule.md) | 장애 뒤 추가한 개발 규칙 |

### Upload Component API
| URI | Method | 설명 |
| --- | --- | --- |
| `/api/events/{event_id}/photos/presigned-urls` | POST | S3 직접 업로드용 Presigned URL 발급 (최대 200개) |
| `/api/events/{event_id}/photos/confirm-upload` | POST | S3 직접 업로드 완료 확인, DB 기록, 썸네일 작업 예약 |

<br>

### Test
| 테스트 | 확인하는 것 |
| --- | --- |
| `test_thumbnail_job_does_not_block_heartbeat` | 썸네일 작업 중 이벤트 루프가 멈추지 않음 |
| `test_confirm_verification_does_not_block_heartbeat` | 업로드 확인 중 이벤트 루프가 멈추지 않음 |
| `test_thumbnail_jobs_respect_concurrency_limit` | 동시 실행 수가 설정값을 넘지 않음 |
| `test_zero_concurrency_schedules_no_thumbnails` | 차단 스위치가 켜지면 썸네일을 예약하지 않음 |
| `test_optimize_failure_uploads_nothing` | 변환 실패 시 아무것도 올리지 않음 |

코드 주석의 `#142`는 회사 저장소의 이슈 번호입니다.
