"""Abstração fina sobre o SDK oficial google-genai com Structured Outputs."""

from __future__ import annotations

from typing import Protocol

from google import genai
from google.genai import types

from text2clima.config import GeminiConfig
from text2clima.schemas import SQLPlan


class LLMClient(Protocol):
    """Protocolo mínimo do cliente LLM para facilitar mocks e testes unitários."""

    @property
    def model_name(self) -> str: ...

    def generate_sql_plan(self, *, system_prompt: str, user_prompt: str) -> SQLPlan: ...

    def synthesize_answer(self, *, prompt: str) -> str: ...


class GeminiClient:
    """Cliente concreto usando google-genai e Pydantic Structured Outputs."""

    def __init__(self, cfg: GeminiConfig) -> None:
        self._cfg = cfg
        self._client = genai.Client(api_key=cfg.api_key)

    @property
    def model_name(self) -> str:
        return self._cfg.model

    def generate_sql_plan(self, *, system_prompt: str, user_prompt: str) -> SQLPlan:
        response = self._client.models.generate_content(
            model=self._cfg.model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=SQLPlan,
                temperature=0.0,
            ),
        )
        if getattr(response, "parsed", None) is not None and isinstance(response.parsed, SQLPlan):
            return response.parsed

        raw_text = (response.text or "").strip()
        if not raw_text:
            raise RuntimeError("A API Gemini retornou uma resposta vazia ao gerar o plano SQL.")
        return SQLPlan.model_validate_json(raw_text)

    def synthesize_answer(self, *, prompt: str) -> str:
        response = self._client.models.generate_content(
            model=self._cfg.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.2,
            ),
        )
        return (response.text or "").strip()

    def list_available_models(self) -> list[str]:
        return [str(m.name) for m in self._client.models.list() if getattr(m, "name", None)]
