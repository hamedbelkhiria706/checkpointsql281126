from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str


class SummariseRequest(BaseModel):
    text: str = Field(..., min_length=10, max_length=10000)
    max_sentences: int = Field(default=3, ge=1, le=10)


class SummariseResponse(BaseModel):
    summary: str
    provider: str
    elapsed_ms: float


class QuizQuestion(BaseModel):
    question: str
    options: list[str]
    answer: str


class Flashcard(BaseModel):
    front: str
    back: str


class StudyPackRequest(BaseModel):
    topic: str = Field(..., min_length=2, max_length=200)
    text: str = Field(..., min_length=10, max_length=10000)


class StudyPackResponse(BaseModel):
    topic: str
    summary: str
    quiz: list[QuizQuestion]
    flashcards: list[Flashcard]
    execution_mode: str
    elapsed_ms: float


class BackgroundJobAccepted(BaseModel):
    job_id: str
    status: str


class BackgroundJobStatus(BaseModel):
    job_id: str
    status: str
    result: StudyPackResponse | None = None
    error: str | None = None
