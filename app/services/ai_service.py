import asyncio
import json
import re
from collections.abc import AsyncIterator, Coroutine
from typing import Any, TypeVar

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)

from app.config import Settings, get_settings
from app.exceptions import AITimeoutError, TemporaryAIServiceError
from app.schemas import Flashcard, QuizQuestion

T = TypeVar("T")


class AIService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.client = (
            AsyncOpenAI(api_key=self.settings.openai_api_key)
            if self.settings.openai_api_key
            else None
        )

    async def _run_with_timeout(self, coro: Coroutine[Any, Any, T]) -> T:
        try:
            return await asyncio.wait_for(
                coro, timeout=self.settings.ai_timeout_seconds
            )
        except TimeoutError as exc:
            raise AITimeoutError(
                "The AI service took too long to respond. Please try again shortly."
            ) from exc
        except (
            APITimeoutError,
            APIConnectionError,
            RateLimitError,
            InternalServerError,
        ) as exc:
            raise TemporaryAIServiceError(
                "The AI service is temporarily unavailable. Please retry in a moment."
            ) from exc

    async def _ask_openai(self, system_prompt: str, user_prompt: str) -> str:
        assert self.client is not None
        response = await self.client.chat.completions.create(
            model=self.settings.openai_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,
        )
        content = response.choices[0].message.content
        return content.strip() if content else ""

    def _split_sentences(self, text: str) -> list[str]:
        parts = re.split(r"(?<=[.!?])\s+", text.strip())
        return [part.strip() for part in parts if part.strip()]

    async def _fake_summarise(self, text: str, max_sentences: int) -> str:
        await asyncio.sleep(self.settings.fake_delay_seconds)
        sentences = self._split_sentences(text)
        if not sentences:
            return text.strip()
        selected = sentences[:max_sentences]
        return " ".join(selected)

    async def summarise(self, text: str, max_sentences: int = 3) -> tuple[str, str]:
        if self.client is not None:
            summary = await self._run_with_timeout(
                self._ask_openai(
                    "Summarise the provided text clearly and concisely.",
                    f"Summarise in at most {max_sentences} sentences:\n\n{text}",
                )
            )
            return summary, f"openai:{self.settings.openai_model}"

        summary = await self._run_with_timeout(
            self._fake_summarise(text, max_sentences)
        )
        return summary, "mock-async"

    async def _generate_summary_task(self, topic: str, text: str) -> str:
        if self.client is not None:
            return await self._ask_openai(
                "Create a concise study summary.",
                f"Topic: {topic}\n\nMaterial:\n{text}",
            )
        await asyncio.sleep(self.settings.fake_delay_seconds)
        sentences = self._split_sentences(text)
        snippet = " ".join(sentences[:2]) if sentences else text.strip()
        return f"[{topic}] {snippet}"

    async def _generate_quiz_task(self, topic: str, text: str) -> list[QuizQuestion]:
        if self.client is not None:
            raw = await self._ask_openai(
                "Return valid JSON array of 2 quiz questions with keys: question, options, answer.",
                f"Topic: {topic}\n\nMaterial:\n{text}",
            )
            items = json.loads(raw)
            return [QuizQuestion(**item) for item in items]

        await asyncio.sleep(self.settings.fake_delay_seconds)
        word_count = len(text.split())
        return [
            QuizQuestion(
                question=f"What is the main focus of the study material on {topic}?",
                options=[
                    f"Core concepts of {topic}",
                    "Unrelated hardware drivers",
                    "Legacy printer configuration",
                ],
                answer=f"Core concepts of {topic}",
            ),
            QuizQuestion(
                question=f"Approximately how many words are in the provided {topic} note?",
                options=[
                    f"About {word_count} words",
                    "Over 50,000 words",
                    "Zero words",
                ],
                answer=f"About {word_count} words",
            ),
        ]

    async def _generate_flashcards_task(self, topic: str, text: str) -> list[Flashcard]:
        if self.client is not None:
            raw = await self._ask_openai(
                "Return valid JSON array of 2 flashcards with keys: front, back.",
                f"Topic: {topic}\n\nMaterial:\n{text}",
            )
            items = json.loads(raw)
            return [Flashcard(**item) for item in items]

        await asyncio.sleep(self.settings.fake_delay_seconds)
        sentences = self._split_sentences(text)
        first_fact = sentences[0] if sentences else text.strip()
        return [
            Flashcard(
                front=f"Key concept in {topic}",
                back=first_fact,
            ),
            Flashcard(
                front=f"Why study {topic}?",
                back=f"Understanding {topic} helps apply the core ideas in practice.",
            ),
        ]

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

    async def generate_study_pack_sequential(
        self, topic: str, text: str
    ) -> tuple[str, list[QuizQuestion], list[Flashcard]]:
        async def _run_sequential() -> tuple[str, list[QuizQuestion], list[Flashcard]]:
            summary = await self._generate_summary_task(topic, text)
            quiz = await self._generate_quiz_task(topic, text)
            flashcards = await self._generate_flashcards_task(topic, text)
            return summary, quiz, flashcards

        return await self._run_with_timeout(_run_sequential())

    async def stream_summary(
        self, text: str, max_sentences: int = 3
    ) -> AsyncIterator[str]:
        summary, _ = await self.summarise(text, max_sentences)
        words = summary.split()
        for index, word in enumerate(words):
            await asyncio.sleep(0.02)
            chunk = word if index == len(words) - 1 else f"{word} "
            yield f"data: {json.dumps({'chunk': chunk})}\n\n"
        yield "data: [DONE]\n\n"
