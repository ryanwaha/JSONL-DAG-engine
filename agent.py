from __future__ import annotations

import json
import os
import socket
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, SecretStr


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


def _get_backend() -> str:
    """Return the active LLM backend: 'gemini' (default) or 'ollama'."""
    return os.getenv("LLM_BACKEND", "ollama").lower()


# Prompt suffixes injected by the Ollama wrapper — tells the model exactly what JSON to emit
_AGENT_JSON_INSTRUCTION = (
    '\n\nRespond ONLY with a JSON object using exactly these two fields:\n'
    '{"message": "<your full reply here>", "summary": "<one sentence summary>"}'
)
_COMPRESSION_JSON_INSTRUCTION = (
    '\n\nRespond ONLY with a JSON object using exactly these two fields:\n'
    '{"summary": "<1-2 sentence branch summary>", "keyword": ["term1", "term2", ...]}'
)


def _extract_agent_response(data: dict) -> AgentResponse:
    """Leniently extract AgentResponse from an arbitrary JSON dict.

    Priority: exact keys → first two string values in insertion order.
    """
    msg = data.get("message") or data.get("response") or data.get("reply") or data.get("answer")
    sm = data.get("summary") or data.get("context") or data.get("synopsis") or data.get("overview")
    if msg is None or sm is None:
        strings = [v for v in data.values() if isinstance(v, str)]
        msg = msg or (strings[0] if strings else "")
        sm = sm or (strings[1] if len(strings) > 1 else strings[0] if strings else "")
    return AgentResponse(message=str(msg), summary=str(sm))


def _extract_compression_response(data: dict) -> CompressionResponse:
    """Leniently extract CompressionResponse from an arbitrary JSON dict."""
    sm = data.get("summary") or data.get("response") or data.get("overview")
    kw = data.get("keyword") or data.get("keywords") or data.get("context") or data.get("terms")
    if sm is None:
        strings = [v for v in data.values() if isinstance(v, str)]
        sm = strings[0] if strings else ""
    if isinstance(kw, str):
        try:
            kw = json.loads(kw) if kw.startswith("[") else [k.strip() for k in kw.split(",")]
        except Exception:
            kw = [kw]
    elif not isinstance(kw, list):
        kw = []
    return CompressionResponse(summary=str(sm), keyword=[str(k) for k in kw])


def _build_ollama_model(schema: type) -> Any:
    """Build a plain Ollama model that injects format instructions into each prompt."""
    load_dotenv()
    model_name = os.getenv("OLLAMA_MODEL", "qwen3.5-2b")
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")

    try:
        from langchain_openai import ChatOpenAI
    except ModuleNotFoundError as exc:
        raise AgentError(
            "Missing dependency `langchain_openai`. Run: pip install langchain-openai"
        ) from exc

    raw_model = ChatOpenAI(
        model=model_name,
        base_url=base_url,
        api_key=SecretStr("ollama"),
        model_kwargs={"response_format": {"type": "json_object"}},
    )

    is_agent = schema == AgentResponse
    instruction = _AGENT_JSON_INSTRUCTION if is_agent else _COMPRESSION_JSON_INSTRUCTION
    extractor = _extract_agent_response if is_agent else _extract_compression_response

    class OllamaWrapper:
        def invoke(self, prompt: str) -> Any:
            result = raw_model.invoke(prompt + instruction)
            text = result.content if hasattr(result, "content") else str(result)
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise AgentError(f"Ollama returned non-JSON output: {text[:200]}") from exc
            return extractor(data)

    return OllamaWrapper()


def _build_structured_model() -> Any:
    if _get_backend() == "ollama":
        return _build_ollama_model(AgentResponse)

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
    if _get_backend() == "ollama":
        return _build_ollama_model(CompressionResponse)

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

    has_conn_refused = any(
        "connection refused" in str(item).lower() or "connect call failed" in str(item).lower()
        for item in chain
    )
    if has_conn_refused and _get_backend() == "ollama":
        model_name = os.getenv("OLLAMA_MODEL", "qwen3.5-2b")
        return (
            f"Connection refused when calling Ollama. "
            f"Ensure Ollama is running (`ollama serve`) and the model is available "
            f"(`ollama pull {model_name}`)."
        )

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
