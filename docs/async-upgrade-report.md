# Async Upgrade Report

## 1. Updated Endpoint Overview

The existing text-processing endpoint selected for the async upgrade is `POST /summarise` (`summarise_text` in [app/main.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/main.py)).

- **Updated async endpoint**: `POST /summarise` (`async def summarise_text`) awaits `ai_service.summarise(payload.text, payload.max_sentences)`.
- **Endpoints kept synchronous (`def`)**: `GET /health` (`health_check`) and `GET /jobs/{job_id}` (`get_job_status`) remain regular `def` functions because they perform no `await` operations.
- **Async AI service**: `AIService` in [app/services/ai_service.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/services/ai_service.py) uses `AsyncOpenAI` when `OPENAI_API_KEY` is configured and falls back to `_fake_summarise` using `await asyncio.sleep(self.settings.fake_delay_seconds)` when no API key is available.
- **Resolved result guarantee**: Because `summarise_text` uses `await ai_service.summarise(...)`, FastAPI resolves the coroutine before serialization and returns a `SummariseResponse` JSON payload (`summary`, `provider`, `elapsed_ms`), never a coroutine object.

---

## 2. Async Execution & Error-Handling Flow

```mermaid
flowchart TD
    A["Client POST /summarise"] --> B["FastAPI ASGI Event Loop"]
    B --> C["async def summarise_text"]
    C --> D["_run_ai_endpoint wrapper"]
    D --> E["await ai_service.summarise(...)"]
    E --> F["await asyncio.wait_for(coro, timeout=ai_timeout_seconds)"]
    F -->|Completed in time| G["HTTP 200 SummariseResponse JSON"]
    F -->|TimeoutError| H["AITimeoutError -> HTTP 504 ai_timeout"]
    F -->|OpenAI transient error| I["TemporaryAIServiceError -> HTTP 503 ai_temporarily_unavailable"]
    F -->|Unhandled Exception| J["HTTP 500 unexpected_error"]
```

### Key Safeguards in the Flow

1. **Timeout Protection**: `_run_with_timeout` wraps AI calls with `asyncio.wait_for(coro, timeout=self.settings.ai_timeout_seconds)` (default `5.0` seconds via `AI_TIMEOUT_SECONDS` in [app/config.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/config.py)). Slow responses raise `AITimeoutError` instead of hanging indefinitely.
2. **Friendly Error Mapping**: `_run_ai_endpoint` in [app/main.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/main.py) converts failures into clean JSON responses without leaking stack traces:
   - `AITimeoutError` -> `504 Gateway Timeout` (`{"error": "ai_timeout", "message": "..."}`)
   - `TemporaryAIServiceError` (mapped from `APITimeoutError`, `APIConnectionError`, `RateLimitError`, `InternalServerError`) -> `503 Service Unavailable` (`{"error": "ai_temporarily_unavailable", "message": "..."}`)
   - Unexpected `Exception` -> `500 Internal Server Error` (`{"error": "unexpected_error", "message": "..."}`)

---

## 3. Sequential vs. Concurrent (`asyncio.gather`) Study-Pack Generation

To generate three independent study outputs (`summary`, `quiz`, and `flashcards`) from the same input, the app implements both a concurrent endpoint (`POST /study-pack`) and a sequential baseline endpoint (`POST /study-pack/sequential`).

### Code Comparison

**Concurrent (`generate_study_pack` in [app/services/ai_service.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/services/ai_service.py)):**

```python
async def generate_study_pack(
    self, topic: str, text: str
) -> tuple[str, list[QuizQuestion], list[Flashcard]]:
    async def _run_concurrent() -> tuple[str, list[QuizQuestion], list[Flashcard]]:
        return await asyncio.gather(
            self._generate_summary_task(topic, text),
            self._generate_quiz_task(topic, text),
            self._generate_flashcards_task(topic, text),
        )

    return await self._run_with_timeout(_run_concurrent())
```

**Sequential (`generate_study_pack_sequential` in [app/services/ai_service.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/services/ai_service.py)):**

```python
async def generate_study_pack_sequential(
    self, topic: str, text: str
) -> tuple[str, list[QuizQuestion], list[Flashcard]]:
    async def _run_sequential() -> tuple[str, list[QuizQuestion], list[Flashcard]]:
        summary = await self._generate_summary_task(topic, text)
        quiz = await self._generate_quiz_task(topic, text)
        flashcards = await self._generate_flashcards_task(topic, text)
        return summary, quiz, flashcards

    return await self._run_with_timeout(_run_sequential())
```

### Behavioral Difference

| Aspect | Sequential (`/study-pack/sequential`) | Concurrent (`/study-pack` with `asyncio.gather`) |
| --- | --- | --- |
| **Execution Order** | Runs summary, waits for completion, runs quiz, waits, then runs flashcards. | Schedules summary, quiz, and flashcards on the event loop at the same time. |
| **Total Wait Time** | Sum of all three delays: `T_summary + T_quiz + T_flashcards`. With `AI_FAKE_DELAY_SECONDS=0.3`, total wait is ~`0.9s` (`~900 ms`). | Bounded by the slowest single task: `max(T_summary, T_quiz, T_flashcards)`. With `AI_FAKE_DELAY_SECONDS=0.3`, total wait is ~`0.3s` (`~300 ms`). |
| **Rate-Limit / Burst Behavior** | Sends 1 upstream AI call at a time. | Sends 3 upstream AI calls concurrently (higher throughput, higher burst concurrency). |
| **Timeout Scope** | `ai_timeout_seconds` covers the combined sum of all three steps. | `ai_timeout_seconds` covers the single slowest concurrent branch. |
| **Best Use Case** | Dependent steps where step B needs step A's output. | Independent I/O tasks whose inputs are already available. |

---

## 4. Optional Demonstrations: Streaming & Background Tasks

Both optional async patterns are implemented in [app/main.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/app/main.py):

1. **Server-Sent Events (SSE) Streaming (`POST /summarise/stream`)**
   - Uses FastAPI's `StreamingResponse(..., media_type="text/event-stream")` backed by the async generator `AIService.stream_summary`.
   - Emits incremental `data: {"chunk": "..."}` events as words are yielded and ends with `data: [DONE]`.
   - Improves perceived responsiveness when generating longer outputs.

2. **Background Job Processing (`POST /study-pack/background` + `GET /jobs/{job_id}`)**
   - `enqueue_study_pack` generates a `job_id`, stores `"pending"` in `job_store`, registers `_process_study_pack_job` with FastAPI `BackgroundTasks`, and immediately returns HTTP `202 Accepted`.
   - The client polls `GET /jobs/{job_id}` (`def get_job_status`) until `status` transitions to `"completed"` (with the `StudyPackResponse` in `result`) or `"failed"` (with `error`).

---

## 5. Timeout Test

The timeout test `test_summarise_timeout_returns_friendly_504` in [tests/test_async_endpoints.py](file:///c:/Users/navigation/Achev%C3%A9s/checkpointsql281126/tests/test_async_endpoints.py) forces `ai_timeout_seconds=0.05` while the async service waits `fake_delay_seconds=0.35`, confirming that `asyncio.wait_for` cancels the slow operation and `/summarise` returns a friendly `504` payload:

```python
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
```

### Running Tests & Live Verification Locally

> [!NOTE]
> Automated test runs inside this sandboxed session stalled during collection/execution and were canceled before completion, so run the commands below in your local terminal to observe live test output.

```powershell
pytest -v
```

To manually test a timeout against a running local server:

```powershell
$env:AI_TIMEOUT_SECONDS = "0.05"
$env:AI_FAKE_DELAY_SECONDS = "0.5"
uvicorn app.main:app --reload
```

Then send a `POST` request to `http://127.0.0.1:8000/summarise`:

```powershell
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/summarise" -ContentType "application/json" -Body '{"text":"FastAPI async endpoints handle concurrent I/O waits without blocking the event loop.","max_sentences":2}'
```

Expected response status: `504` with `{"error":"ai_timeout","message":"The AI service took too long to respond. Please try again shortly."}`.

---

## 6. When `async` Helps (and When It Does Not)

**When `async` helps:**
- **I/O-bound workloads**: Calling LLM APIs (`AsyncOpenAI`), external REST/GraphQL endpoints (`httpx.AsyncClient`), async database drivers, or Redis. While one coroutine awaits network bytes, the event loop handles other incoming requests.
- **Independent fan-out**: Generating multiple outputs in parallel with `asyncio.gather` (like `summary`, `quiz`, and `flashcards` in `/study-pack`), reducing end-to-end latency from the sum of waits to the slowest single wait.
- **Streaming responses**: Yielding SSE chunks over long-lived HTTP connections without tying up a worker thread per client.

**When `async` does not help (or can hurt):**
- **Purely synchronous or trivial handlers**: Endpoints like `/health` or `/jobs/{job_id}` that only read in-memory state should remain `def` rather than `async def`.
- **Blocking synchronous calls inside `async def`**: Calling `time.sleep()`, `requests.get()`, or synchronous DB drivers inside an `async def` blocks the entire event loop for all users.
- **CPU-bound tasks**: Heavy data parsing, cryptography, image/PDF rendering, or local model inference do not yield during execution; they require `ProcessPoolExecutor` or dedicated worker queues rather than `asyncio` alone.
