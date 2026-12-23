"""LLM factory and strict structured-output helper.

Works with any OpenAI-compatible endpoint (OpenAI, OpenRouter, Gemini's
OpenAI-compatible API, or a custom gateway). `invoke_structured` asks the model
for a Pydantic schema via `with_structured_output`, and falls back to a manual
JSON round-trip when a provider does not support structured output natively.
"""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel

from config.settings import Settings

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Base error for LLM failures."""


class LLMConfigError(LLMError):
    """Missing/invalid LLM configuration (no key, bad auth, missing package)."""


class LLMOutputError(LLMError):
    """The model did not return a valid object for the requested schema."""


def get_chat_model(settings: Settings, temperature: float, agent_name: str = "agent"):
    """Build a `ChatOpenAI` client pointed at the configured provider."""
    api_key = settings.resolved_llm_key()
    if not api_key:
        raise LLMConfigError(
            "کلید LLM تنظیم نشده است. مقدار LLM_API_KEY (یا OPENAI_API_KEY) را در فایل .env قرار دهید."
        )
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise LLMConfigError("بسته langchain-openai نصب نیست. `pip install -r requirements.txt` را اجرا کنید.") from exc

    kwargs: dict[str, Any] = {
        "model": settings.llm_model,
        "api_key": api_key,
        "temperature": temperature,
        "timeout": settings.llm_timeout_seconds,
        "max_retries": settings.llm_max_retries,
    }
    if settings.llm_base_url:
        kwargs["base_url"] = settings.llm_base_url
    return ChatOpenAI(**kwargs)


def extract_text(response: Any) -> str:
    """Get plain text from a LangChain AIMessage (handles content blocks)."""
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in {"text", "output_text"}:
                parts.append(str(block.get("text", "")))
        return "\n".join(parts)
    return str(content or "")


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply (tolerates code fences)."""
    text = (raw_text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("پاسخ مدل شامل شیء JSON نبود.")
    candidate = text[start : end + 1]
    data = json.loads(candidate)
    if not isinstance(data, dict):
        raise ValueError("ریشهٔ JSON باید یک شیء باشد.")
    return data


def _is_auth_error(exc: Exception) -> bool:
    message = str(exc).lower()
    markers = ("401", "unauthorized", "authentication", "invalid_api_key", "incorrect api key", "invalid api key", "no auth credentials")
    return any(marker in message for marker in markers)


def invoke_structured(
    settings: Settings,
    schema: type[T],
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.2,
    agent_name: str = "agent",
) -> T:
    """Run one model call and return an instance of `schema`.

    Two strategies are attempted in order:
      1. Native structured output (`with_structured_output`).
      2. Plain completion with a JSON-only instruction, then Pydantic validation.
    """
    llm = get_chat_model(settings, temperature, agent_name=agent_name)
    messages = [("system", system_prompt), ("human", user_prompt)]

    structured_error: Exception | None = None
    try:
        structured_llm = llm.with_structured_output(schema)
        result = structured_llm.invoke(messages)
        if isinstance(result, schema):
            return result
        if isinstance(result, dict):
            return schema.model_validate(result)
        if isinstance(result, str):
            return schema.model_validate_json(extract_json_object(result))
        return schema.model_validate(result)
    except LLMConfigError:
        raise
    except Exception as exc:  # provider may not support json_schema/function calling
        if _is_auth_error(exc):
            raise LLMConfigError(f"احراز هویت LLM ناموفق بود: {exc}") from exc
        structured_error = exc

    json_instruction = (
        "پاسخ را فقط به صورت یک شیء JSON معتبر و بدون هیچ متن اضافه، بدون ``` و بدون توضیح برگردان. "
        "ساختار پاسخ باید دقیقاً با این JSON Schema سازگار باشد:\n"
        + json.dumps(schema.model_json_schema(), ensure_ascii=False)
    )
    try:
        response = llm.invoke(messages + [("human", json_instruction)])
        data = extract_json_object(extract_text(response))
        return schema.model_validate(data)
    except LLMConfigError:
        raise
    except Exception as exc:
        if _is_auth_error(exc):
            raise LLMConfigError(f"احراز هویت LLM ناموفق بود: {exc}") from exc
        raise LLMOutputError(
            f"ایجنت «{agent_name}» خروجی ساختاریافتهٔ معتبر برای {schema.__name__} تولید نکرد. "
            f"خطای ساختاریافته: {structured_error} | خطای JSON: {exc}"
        ) from exc
