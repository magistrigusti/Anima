import logging
from typing import Literal, Sequence, TypedDict

import httpx

from config import Settings


logger = logging.getLogger(__name__)


ChatRole = Literal["system", "user", "assistant"]


class ChatMessage(TypedDict):
    role: ChatRole
    content: str


class NvidiaClientError(Exception):
    """Ошибка обращения к NVIDIA NIM API."""


class NvidiaClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def is_configured(self) -> bool:
        return bool(self._settings.nvidia_api_key or self._settings.nvidia_fallback_api_key)

    async def create_chat_completion(
        self,
        messages: Sequence[ChatMessage],
    ) -> str:
        if not self.is_configured:
            raise NvidiaClientError("NVIDIA_API_KEY не задан.")

        models = dict.fromkeys((
            self._settings.nvidia_model,
            self._settings.nvidia_fallback_model,
            self._settings.nvidia_second_fallback_model,
        ))
        errors: list[str] = []

        for model in models:
            try:
                return await self._send_chat_completion(
                    messages=messages,
                    model=model,
                )
            except NvidiaClientError as error:
                logger.warning("Попытка NVIDIA NIM завершилась ошибкой: %s", error)
                errors.append(str(error))

        raise NvidiaClientError(" | ".join(errors))

    async def _send_chat_completion(
        self,
        messages: Sequence[ChatMessage],
        model: str,
    ) -> str:
        payload = self._build_payload(messages, model)
        endpoint = self._build_endpoint()
        fallback_key = self._settings.nvidia_fallback_api_key
        api_key = self._settings.nvidia_api_key or fallback_key

        try:
            async with httpx.AsyncClient(
                timeout=self._settings.nvidia_timeout_seconds,
            ) as client:
                response = await client.post(
                    endpoint,
                    headers=self._build_headers(api_key),
                    json=payload,
                )
                if (
                    response.status_code in {401, 403, 429}
                    and fallback_key
                    and fallback_key != api_key
                ):
                    response = await client.post(
                        endpoint,
                        headers=self._build_headers(fallback_key),
                        json=payload,
                    )
        except httpx.HTTPError as error:
            raise NvidiaClientError(
                f"{model}: NVIDIA API недоступен ({type(error).__name__})."
            ) from error

        if not response.is_success:
            raise NvidiaClientError(
                f"{model}: NVIDIA API вернул HTTP {response.status_code}."
            )

        try:
            data = response.json()
        except ValueError as error:
            raise NvidiaClientError(f"{model}: NVIDIA API вернул неверный JSON.") from error
        try:
            return self._extract_answer(data)
        except NvidiaClientError as error:
            raise NvidiaClientError(f"{model}: {error}") from error

    def _build_payload(
        self,
        messages: Sequence[ChatMessage],
        model: str,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": model,
            "messages": list(messages),
            "temperature": self._settings.nvidia_temperature,
            "top_p": self._settings.nvidia_top_p,
            "max_tokens": self._settings.nvidia_max_tokens,
        }

        if model.startswith("nvidia/nemotron-"):
            reasoning_budget = self._settings.nvidia_reasoning_budget
            thinking = self._settings.nvidia_enable_thinking and reasoning_budget > 0
            payload["chat_template_kwargs"] = {"enable_thinking": thinking}
            if thinking and model not in {
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "nvidia/nemotron-3.5-bolt-e4b",
            }:
                payload["reasoning_budget"] = reasoning_budget

        return payload

    def _build_headers(self, api_key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    def _build_endpoint(self) -> str:
        base_url = self._settings.nvidia_base_url.rstrip("/")

        return f"{base_url}/chat/completions"

    def _extract_answer(self, data: object) -> str:
        if not isinstance(data, dict):
            raise NvidiaClientError("NVIDIA API вернул не JSON-объект.")

        choices = data.get("choices")

        if not isinstance(choices, list) or not choices:
            raise NvidiaClientError("NVIDIA API вернул ответ без choices.")

        first_choice = choices[0]

        if not isinstance(first_choice, dict):
            raise NvidiaClientError("NVIDIA API вернул неправильный choice.")

        message = first_choice.get("message")

        if not isinstance(message, dict):
            raise NvidiaClientError("NVIDIA API вернул choice без message.")

        content = message.get("content")

        if not isinstance(content, str) or not content.strip():
            raise NvidiaClientError("NVIDIA API вернул пустой текст.")

        return content.strip()
