from __future__ import annotations

import os
import socket
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError


class AgentError(RuntimeError):
    pass


class AgentResponse(BaseModel):
    message: str = Field(description="assistant reply")
    summary: str = Field(description="dense summary of the reply")


class CompressionResponse(BaseModel):
    summary: str = Field(description="1-2 sentence branch summary")
    keyword: list[str] = Field(description="key terms, code names, error messages")


_structured_model: Any = None
_compression_model: Any = None  # C7: separate singleton for CompressionResponse schema


def _build_structured_model() -> Any:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise AgentError("GEMINI_API_KEY is not set. Please configure it in your environment.")

    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except ModuleNotFoundError as exc:
        raise AgentError(
            "Missing dependency `langchain_google_genai`. Install it to enable `ask`."
        ) from exc

    model = ChatGoogleGenerativeAI(
        model="gemini-2.5-flash-lite",
        google_api_key=api_key,
    )
    return model.with_structured_output(
        schema=AgentResponse.model_json_schema(),
        method="json_schema",
    )


def _get_structured_model() -> Any:
    global _structured_model
    if _structured_model is None:
        _structured_model = _build_structured_model()
    return _structured_model


def _build_compression_model() -> Any:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise AgentError("GEMINI_API_KEY is not set. Please configure it in your environment.")

    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except ModuleNotFoundError as exc:
        raise AgentError(
            "Missing dependency `langchain_google_genai`. Install it to enable compression."
        ) from exc

    model = ChatGoogleGenerativeAI(
        model="gemini-2.5-flash-lite",
        google_api_key=api_key,
    )
    return model.with_structured_output(
        schema=CompressionResponse.model_json_schema(),
        method="json_schema",
    )


def _get_compression_model() -> Any:
    global _compression_model
    if _compression_model is None:
        _compression_model = _build_compression_model()
    return _compression_model


def _coerce_response(raw: Any) -> AgentResponse:
    if isinstance(raw, AgentResponse):
        return raw

    try:
        return AgentResponse.model_validate(raw)
    except ValidationError as exc:
        raise AgentError(f"Model response did not match expected schema: {exc}") from exc


def _flatten_exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return chain


def _format_invoke_error(exc: Exception) -> str:
    chain = _flatten_exception_chain(exc)
    text_blob = " | ".join(str(item) for item in chain).lower()
    errno_11001 = "11001" in text_blob
    has_dns_signal = ("getaddrinfo failed" in text_blob) or errno_11001
    has_gaierror = any(isinstance(item, socket.gaierror) for item in chain)

    if has_dns_signal or has_gaierror:
        return (
            "Network DNS resolution failed when calling Gemini "
            "(getaddrinfo/errno 11001). Check internet connection, DNS, proxy, "
            "or firewall rules, then retry."
        )

    return f"Model invocation failed: {exc}"


def generate(prompt: str) -> AgentResponse:
    if not prompt.strip():
        raise ValueError("prompt cannot be empty")

    try:
        raw = _get_structured_model().invoke(prompt)
    except AgentError:
        raise
    except Exception as exc:
        raise AgentError(_format_invoke_error(exc)) from exc

    return _coerce_response(raw)


def generate_compression(prompt: str) -> CompressionResponse:
    if not prompt.strip():
        raise ValueError("prompt cannot be empty")

    try:
        raw = _get_compression_model().invoke(prompt)
    except AgentError:
        raise
    except Exception as exc:
        raise AgentError(_format_invoke_error(exc)) from exc

    if isinstance(raw, CompressionResponse):
        return raw
    try:
        return CompressionResponse.model_validate(raw)
    except Exception as exc:
        raise AgentError(f"Compression response did not match expected schema: {exc}") from exc
