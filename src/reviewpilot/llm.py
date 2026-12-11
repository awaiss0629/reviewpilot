"""Centralized Gemini API gateway with SQLite caching, retries, and model fallback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, TypeVar

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from reviewpilot.models import LLMCallMetadata

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_PRIMARY_MODEL = "gemini-4-hydrogen"
DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TERTIARY_MODEL = "gemini-3.6-flash"
DEFAULT_HTTP_TIMEOUT_MS = 45_000
_PLACEHOLDER_GEMINI_KEY = "your_gemini_api_key_here"
DEFAULT_CACHE_PATH = Path(__file__).resolve().parents[2] / ".cache" / "llm_cache.db"

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class MissingGeminiKeyError(RuntimeError):
    """Raised when GEMINI_API_KEY is missing or still set to the placeholder."""


class SQLiteLLMCache:
    """Lightweight SQLite key-value cache for deterministic Gemini prompt replay."""

    def __init__(self, db_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS llm_cache (
                        cache_key TEXT PRIMARY KEY,
                        model TEXT NOT NULL,
                        response_text TEXT NOT NULL,
                        created_at REAL NOT NULL
                    )
                    """
                )
        finally:
            conn.close()

    @staticmethod
    def make_key(
        model: str,
        system_prompt: str,
        prompt: str,
        schema_json: str,
        temperature: float,
    ) -> str:
        """Compute a deterministic SHA-256 cache key for a request."""
        payload = json.dumps(
            {
                "model": model,
                "system_prompt": system_prompt,
                "prompt": prompt,
                "schema_json": schema_json,
                "temperature": round(float(temperature), 4),
            },
            sort_keys=True,
            ensure_ascii=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, cache_key: str) -> tuple[str, str] | None:
        """Return (model, response_text) if cached, else None."""
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT model, response_text FROM llm_cache WHERE cache_key = ?",
                (cache_key,),
            )
            row = cur.fetchone()
            return (str(row[0]), str(row[1])) if row else None
        finally:
            conn.close()

    def set(self, cache_key: str, model: str, response_text: str) -> None:
        """Insert or overwrite a cached Gemini response."""
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO llm_cache (cache_key, model, response_text, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (cache_key, model, response_text, time.time()),
                )
        finally:
            conn.close()


def get_gemini_api_key() -> str:
    """Read and validate GEMINI_API_KEY from environment/.env."""
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == _PLACEHOLDER_GEMINI_KEY:
        raise MissingGeminiKeyError(
            "GEMINI_API_KEY is missing or still set to the placeholder in .env. "
            "Create a free key at https://aistudio.google.com/apikey and paste it into .env."
        )
    return api_key


def _create_genai_client() -> genai.Client:
    """Instantiate the official google-genai client using GEMINI_API_KEY."""
    return genai.Client(
        api_key=get_gemini_api_key(),
        http_options=types.HttpOptions(timeout=DEFAULT_HTTP_TIMEOUT_MS),
    )


def _resolve_models(
    primary_model: str | None,
    fallback_model: str | None,
) -> list[str]:
    """Resolve ordered deduplicated [primary, fallback, ...] model names."""
    primary = (
        (primary_model or "").strip()
        or os.getenv("GEMINI_MODEL", "").strip()
        or DEFAULT_PRIMARY_MODEL
    )
    fallback = (
        (fallback_model or "").strip()
        or os.getenv("GEMINI_FALLBACK_MODEL", "").strip()
        or DEFAULT_FALLBACK_MODEL
    )
    models = [primary]
    if fallback and fallback not in models:
        models.append(fallback)
    if fallback_model is None and DEFAULT_TERTIARY_MODEL not in models:
        models.append(DEFAULT_TERTIARY_MODEL)
    return models


def _is_retryable_error(exc: Exception) -> bool:
    """Return True for transient network errors, rate limits (429), or 5xx errors."""
    if isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, errors.APIError):
        return exc.code in {429, 500, 502, 503, 504}
    return False


def _should_fallback_immediately(exc: Exception) -> bool:
    """Return True when a model is unavailable (404), zero-quota, or daily-quota exhausted."""
    if not isinstance(exc, errors.APIError):
        return False
    if exc.code == 404:
        return True
    if exc.code == 429:
        lower = str(exc).lower()
        return "limit: 0" in lower or "perday" in lower or "requests per day" in lower
    return False


def _parse_retry_delay_seconds(exc: Exception) -> float | None:
    """Extract a server-suggested retry delay in seconds from a Gemini APIError."""
    text = str(exc)
    match = re.search(r"retry in ([0-9]+(?:\.[0-9]+)?)s", text, re.IGNORECASE)
    if match is None:
        match = re.search(r"'retryDelay':\s*'([0-9]+(?:\.[0-9]+)?)s'", text, re.IGNORECASE)
    return float(match.group(1)) if match else None


def _extract_response_text(response: Any) -> str:
    """Extract raw text or serialized parsed model from a GenerateContentResponse."""
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return text
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, BaseModel):
        return parsed.model_dump_json()
    raise RuntimeError("Gemini returned an empty response body.")


def _call_gemini_with_fallback(
    *,
    prompt: str,
    system_prompt: str = "",
    response_schema: type[BaseModel] | None = None,
    temperature: float = 0.1,
    use_cache: bool = True,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    client: Any = None,
    cache_path: Path | None = None,
    max_retries: int = 2,
    base_delay: float = 1.5,
) -> tuple[str, LLMCallMetadata]:
    """Execute a Gemini generation call with SQLite cache, retries, and model fallback."""
    started = time.perf_counter()
    models_to_try = _resolve_models(primary_model, fallback_model)
    schema_json = (
        json.dumps(response_schema.model_json_schema(), sort_keys=True)
        if response_schema is not None
        else ""
    )

    cache = SQLiteLLMCache(cache_path or DEFAULT_CACHE_PATH) if use_cache else None
    if cache is not None:
        for model_name in models_to_try:
            key = cache.make_key(model_name, system_prompt, prompt, schema_json, temperature)
            cached_hit = cache.get(key)
            if cached_hit is not None:
                cached_model, cached_text = cached_hit
                if response_schema is not None:
                    try:
                        response_schema.model_validate_json(cached_text)
                    except ValidationError:
                        continue
                elapsed = time.perf_counter() - started
                return cached_text, LLMCallMetadata(
                    model_used=cached_model,
                    cached=True,
                    latency_seconds=round(elapsed, 4),
                    attempts=0,
                )

    active_client = client if client is not None else _create_genai_client()
    config_kwargs: dict[str, Any] = {"temperature": temperature}
    if system_prompt.strip():
        config_kwargs["system_instruction"] = system_prompt.strip()
    if response_schema is not None:
        config_kwargs["response_mime_type"] = "application/json"
        config_kwargs["response_schema"] = response_schema
    config = types.GenerateContentConfig(**config_kwargs)

    last_error: Exception | None = None
    total_attempts = 0
    retry_budget = max(1, max_retries)

    for model_name in models_to_try:
        for attempt in range(retry_budget):
            total_attempts += 1
            try:
                response = active_client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                )
                raw_text = _extract_response_text(response)
                if response_schema is not None:
                    response_schema.model_validate_json(raw_text)

                if cache is not None:
                    key = cache.make_key(
                        model_name, system_prompt, prompt, schema_json, temperature
                    )
                    cache.set(key, model_name, raw_text)

                elapsed = time.perf_counter() - started
                return raw_text, LLMCallMetadata(
                    model_used=model_name,
                    cached=False,
                    latency_seconds=round(elapsed, 4),
                    attempts=total_attempts,
                )
            except ValidationError as exc:
                last_error = exc
                logger.warning(
                    "Model '%s' returned invalid JSON schema output (attempt %d/%d): %s",
                    model_name,
                    attempt + 1,
                    retry_budget,
                    exc,
                )
                if attempt + 1 < retry_budget:
                    time.sleep(base_delay * (2**attempt))
                    continue
                break
            except Exception as exc:
                last_error = exc
                if _should_fallback_immediately(exc):
                    logger.warning(
                        "Model '%s' is unavailable on this tier/API version (%s); trying fallback model.",
                        model_name,
                        getattr(exc, "code", "error"),
                    )
                    break
                if isinstance(exc, errors.APIError) and not _is_retryable_error(exc):
                    raise RuntimeError(
                        f"Gemini API error ({exc.code}) on model '{model_name}': "
                        f"{getattr(exc, 'message', '') or exc}"
                    ) from exc
                if _is_retryable_error(exc):
                    logger.warning(
                        "Transient Gemini error on '%s' (attempt %d/%d): %s",
                        model_name,
                        attempt + 1,
                        retry_budget,
                        exc,
                    )
                    if attempt + 1 < retry_budget:
                        sleep_seconds = base_delay * (2**attempt)
                        if model_name == models_to_try[-1]:
                            retry_hint = _parse_retry_delay_seconds(exc)
                            if retry_hint is not None:
                                sleep_seconds = min(max(sleep_seconds, retry_hint + 1.0), 25.0)
                        time.sleep(sleep_seconds)
                        continue
                    break
                raise RuntimeError(f"Unexpected Gemini failure on '{model_name}': {exc}") from exc

    raise RuntimeError(
        f"All Gemini models failed ({', '.join(models_to_try)}) after {total_attempts} "
        f"attempt(s). Last error: {last_error}"
    ) from last_error


def generate_structured(
    prompt: str,
    response_schema: type[_ModelT],
    *,
    system_prompt: str = "",
    temperature: float = 0.1,
    use_cache: bool = True,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    client: Any = None,
    cache_path: Path | None = None,
    max_retries: int = 2,
    base_delay: float = 1.5,
) -> tuple[_ModelT, LLMCallMetadata]:
    """Generate and validate a Pydantic-structured response from Gemini."""
    raw_text, meta = _call_gemini_with_fallback(
        prompt=prompt,
        system_prompt=system_prompt,
        response_schema=response_schema,
        temperature=temperature,
        use_cache=use_cache,
        primary_model=primary_model,
        fallback_model=fallback_model,
        client=client,
        cache_path=cache_path,
        max_retries=max_retries,
        base_delay=base_delay,
    )
    return response_schema.model_validate_json(raw_text), meta


async def agenerate_structured(
    prompt: str,
    response_schema: type[_ModelT],
    *,
    system_prompt: str = "",
    temperature: float = 0.1,
    use_cache: bool = True,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    client: Any = None,
    cache_path: Path | None = None,
    max_retries: int = 2,
    base_delay: float = 1.5,
) -> tuple[_ModelT, LLMCallMetadata]:
    """Async wrapper around generate_structured."""
    return await asyncio.to_thread(
        generate_structured,
        prompt,
        response_schema,
        system_prompt=system_prompt,
        temperature=temperature,
        use_cache=use_cache,
        primary_model=primary_model,
        fallback_model=fallback_model,
        client=client,
        cache_path=cache_path,
        max_retries=max_retries,
        base_delay=base_delay,
    )


def generate_text(
    prompt: str,
    *,
    system_prompt: str = "",
    temperature: float = 0.2,
    use_cache: bool = True,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    client: Any = None,
    cache_path: Path | None = None,
    max_retries: int = 2,
    base_delay: float = 1.5,
) -> tuple[str, LLMCallMetadata]:
    """Generate a plain-text response from Gemini."""
    return _call_gemini_with_fallback(
        prompt=prompt,
        system_prompt=system_prompt,
        response_schema=None,
        temperature=temperature,
        use_cache=use_cache,
        primary_model=primary_model,
        fallback_model=fallback_model,
        client=client,
        cache_path=cache_path,
        max_retries=max_retries,
        base_delay=base_delay,
    )


async def agenerate_text(
    prompt: str,
    *,
    system_prompt: str = "",
    temperature: float = 0.2,
    use_cache: bool = True,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    client: Any = None,
    cache_path: Path | None = None,
    max_retries: int = 2,
    base_delay: float = 1.5,
) -> tuple[str, LLMCallMetadata]:
    """Async wrapper around generate_text."""
    return await asyncio.to_thread(
        generate_text,
        prompt,
        system_prompt=system_prompt,
        temperature=temperature,
        use_cache=use_cache,
        primary_model=primary_model,
        fallback_model=fallback_model,
        client=client,
        cache_path=cache_path,
        max_retries=max_retries,
        base_delay=base_delay,
    )
