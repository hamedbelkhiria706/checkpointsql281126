import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

from fastapi import BackgroundTasks, Depends, FastAPI, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.exceptions import AITimeoutError, TemporaryAIServiceError
from app.schemas import (
    BackgroundJobAccepted,
    BackgroundJobStatus,
    HealthResponse,
    StudyPackRequest,
    StudyPackResponse,
    SummariseRequest,
    SummariseResponse,
)
from app.services.ai_service import AIService

app = FastAPI(title="Async AI Upgrade Service", version="1.0.0")

job_store: dict[str, BackgroundJobStatus] = {}

R = TypeVar("R")


def get_ai_service() -> AIService:
    return AIService()


def _error_response(status_code: int, error_code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error_code, "message": message},
    )


async def _run_ai_endpoint(
    operation: Callable[[], Awaitable[R]],
    unexpected_message: str,
) -> R | JSONResponse:
    try:
        return await operation()
    except AITimeoutError as exc:
        return _error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "ai_timeout",
            str(exc),
        )
    except TemporaryAIServiceError as exc:
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "ai_temporarily_unavailable",
            str(exc),
        )
    except Exception:
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "unexpected_error",
            unexpected_message,
        )


@app.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    return HealthResponse(status="ok")


@app.post("/summarise", response_model=SummariseResponse)
async def summarise_text(
    payload: SummariseRequest,
    ai_service: AIService = Depends(get_ai_service),
) -> SummariseResponse | JSONResponse:
    async def _execute() -> SummariseResponse:
        started = time.perf_counter()
        summary, provider = await ai_service.summarise(
            payload.text, payload.max_sentences
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return SummariseResponse(
            summary=summary,
            provider=provider,
            elapsed_ms=elapsed_ms,
        )

    return await _run_ai_endpoint(
        _execute,
        "Something went wrong while generating your summary. Please try again.",
    )


@app.post("/study-pack", response_model=StudyPackResponse)
async def create_study_pack(
    payload: StudyPackRequest,
    ai_service: AIService = Depends(get_ai_service),
) -> StudyPackResponse | JSONResponse:
    async def _execute() -> StudyPackResponse:
        started = time.perf_counter()
        summary, quiz, flashcards = await ai_service.generate_study_pack(
            payload.topic, payload.text
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return StudyPackResponse(
            topic=payload.topic,
            summary=summary,
            quiz=quiz,
            flashcards=flashcards,
            execution_mode="concurrent",
            elapsed_ms=elapsed_ms,
        )

    return await _run_ai_endpoint(
        _execute,
        "Something went wrong while building your study pack. Please try again.",
    )


@app.post("/study-pack/sequential", response_model=StudyPackResponse)
async def create_study_pack_sequential(
    payload: StudyPackRequest,
    ai_service: AIService = Depends(get_ai_service),
) -> StudyPackResponse | JSONResponse:
    async def _execute() -> StudyPackResponse:
        started = time.perf_counter()
        summary, quiz, flashcards = await ai_service.generate_study_pack_sequential(
            payload.topic, payload.text
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return StudyPackResponse(
            topic=payload.topic,
            summary=summary,
            quiz=quiz,
            flashcards=flashcards,
            execution_mode="sequential",
            elapsed_ms=elapsed_ms,
        )

    return await _run_ai_endpoint(
        _execute,
        "Something went wrong while building your study pack. Please try again.",
    )


@app.post("/summarise/stream")
async def stream_summarise(
    payload: SummariseRequest,
    ai_service: AIService = Depends(get_ai_service),
) -> StreamingResponse:
    return StreamingResponse(
        ai_service.stream_summary(payload.text, payload.max_sentences),
        media_type="text/event-stream",
    )


async def _process_study_pack_job(
    job_id: str,
    topic: str,
    text: str,
    ai_service: AIService,
) -> None:
    started = time.perf_counter()
    try:
        summary, quiz, flashcards = await ai_service.generate_study_pack(topic, text)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        job_store[job_id] = BackgroundJobStatus(
            job_id=job_id,
            status="completed",
            result=StudyPackResponse(
                topic=topic,
                summary=summary,
                quiz=quiz,
                flashcards=flashcards,
                execution_mode="concurrent",
                elapsed_ms=elapsed_ms,
            ),
        )
    except Exception as exc:
        job_store[job_id] = BackgroundJobStatus(
            job_id=job_id,
            status="failed",
            error=str(exc),
        )


@app.post(
    "/study-pack/background",
    response_model=BackgroundJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_study_pack(
    payload: StudyPackRequest,
    background_tasks: BackgroundTasks,
    ai_service: AIService = Depends(get_ai_service),
) -> BackgroundJobAccepted:
    job_id = str(uuid.uuid4())
    job_store[job_id] = BackgroundJobStatus(job_id=job_id, status="pending")
    background_tasks.add_task(
        _process_study_pack_job,
        job_id,
        payload.topic,
        payload.text,
        ai_service,
    )
    return BackgroundJobAccepted(job_id=job_id, status="pending")


@app.get("/jobs/{job_id}", response_model=BackgroundJobStatus)
def get_job_status(job_id: str) -> BackgroundJobStatus | JSONResponse:
    job = job_store.get(job_id)
    if job is None:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "job_not_found",
            f"No background job found for id '{job_id}'.",
        )
    return job
