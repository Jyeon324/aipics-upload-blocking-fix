# 개발 규칙 (회사 저장소 CLAUDE.md에서 발췌)

이 장애 이후 추가한 규칙입니다.

- 엔드포인트 함수는 DB 세션에 맞춤: `get_async_db` → `async def`, 동기 `get_db` → `def`(FastAPI가 스레드풀에서 실행). `async def` 안에서 동기 DB·boto3 호출 금지 — 이벤트 루프가 멈춰 `/health`까지 실패함(#5, #152).
