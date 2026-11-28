import inspect

import httpx
import pytest

from app.config import Settings
from app.exceptions import TemporaryAIServiceError
from app.main import app, get_ai_service, health_check, summarise_text
from app.services.ai_service import AIService

SAMPLE_TEXT = (
    "FastAPI uses ASGI and asyncio to handle concurrent I/O efficiently. "
    "When an endpoint awaits a network request, the event loop can serve other requests. "
    "CPU-bound tasks still benefit from process pools rather than asyncio alone."
)


@pytest.fixture(autouse=True)
def clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


async def test_health_is_sync_and_returns_ok() -> None:
    assert not inspect.iscoroutinefunction(health_check)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_summarise_is_async_and_returns_final_result() -> None:
    assert inspect.iscoroutinefunction(summarise_text)
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        Settings(fake_delay_seconds=0.05, ai_timeout_seconds=1.0)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/summarise",
            json={"text": SAMPLE_TEXT, "max_sentences": 2},
        )
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data["summary"], str)
    assert "coroutine" not in data["summary"].lower()
    assert data["provider"] == "mock-async"
    assert data["elapsed_ms"] >= 40


async def test_summarise_timeout_returns_friendly_504() -> None:
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        Settings(fake_delay_seconds=0.35, ai_timeout_seconds=0.05)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/summarise",
            json={"text": SAMPLE_TEXT, "max_sentences": 2},
        )
    assert response.status_code == 504
    data = response.json()
    assert data["error"] == "ai_timeout"
    assert "too long" in data["message"].lower()


async def test_summarise_temporary_api_failure_returns_friendly_503() -> None:
    class FailingAIService(AIService):
        async def summarise(self, text: str, max_sentences: int = 3) -> tuple[str, str]:
            raise TemporaryAIServiceError(
                "The AI service is temporarily unavailable. Please retry in a moment."
            )

    app.dependency_overrides[get_ai_service] = lambda: FailingAIService(
        Settings(fake_delay_seconds=0.01, ai_timeout_seconds=1.0)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/summarise",
            json={"text": SAMPLE_TEXT, "max_sentences": 2},
        )
    assert response.status_code == 503
    data = response.json()
    assert data["error"] == "ai_temporarily_unavailable"
    assert "temporarily unavailable" in data["message"].lower()


async def test_summarise_unexpected_error_returns_friendly_500() -> None:
    class BrokenAIService(AIService):
        async def summarise(self, text: str, max_sentences: int = 3) -> tuple[str, str]:
            raise RuntimeError("internal secret traceback")

    app.dependency_overrides[get_ai_service] = lambda: BrokenAIService(
        Settings(fake_delay_seconds=0.01, ai_timeout_seconds=1.0)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/summarise",
            json={"text": SAMPLE_TEXT, "max_sentences": 2},
        )
    assert response.status_code == 500
    data = response.json()
    assert data["error"] == "unexpected_error"
    assert "internal secret traceback" not in data["message"]


async def test_study_pack_gather_runs_concurrently_faster_than_sequential() -> None:
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        Settings(fake_delay_seconds=0.15, ai_timeout_seconds=2.0)
    )
    transport = httpx.ASGITransport(app=app)
    payload = {"topic": "Python Asyncio", "text": SAMPLE_TEXT}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        concurrent_resp = await client.post("/study-pack", json=payload)
        sequential_resp = await client.post("/study-pack/sequential", json=payload)

    assert concurrent_resp.status_code == 200
    assert sequential_resp.status_code == 200

    concurrent_data = concurrent_resp.json()
    sequential_data = sequential_resp.json()

    assert concurrent_data["execution_mode"] == "concurrent"
    assert sequential_data["execution_mode"] == "sequential"
    assert len(concurrent_data["quiz"]) == 2
    assert len(concurrent_data["flashcards"]) == 2
    assert concurrent_data["summary"]
    assert concurrent_data["elapsed_ms"] < sequential_data["elapsed_ms"] * 0.65


async def test_stream_summarise_returns_sse_events() -> None:
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        Settings(fake_delay_seconds=0.01, ai_timeout_seconds=1.0)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/summarise/stream",
            json={"text": SAMPLE_TEXT, "max_sentences": 1},
        )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert "data: [DONE]" in response.text


async def test_background_study_pack_completes_job() -> None:
    app.dependency_overrides[get_ai_service] = lambda: AIService(
        Settings(fake_delay_seconds=0.02, ai_timeout_seconds=1.0)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        create_resp = await client.post(
            "/study-pack/background",
            json={"topic": "FastAPI", "text": SAMPLE_TEXT},
        )
        assert create_resp.status_code == 202
        job_id = create_resp.json()["job_id"]

        status_resp = await client.get(f"/jobs/{job_id}")
    assert status_resp.status_code == 200
    job_data = status_resp.json()
    assert job_data["status"] == "completed"
    assert job_data["result"]["topic"] == "FastAPI"
    assert len(job_data["result"]["quiz"]) == 2
