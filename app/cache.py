"""Async Redis cache helpers for code lookup and search results."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import orjson
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import RedisError

from app.config import get_settings
from app.metrics import record_cache_hit, record_cache_miss, resolve_cache_tipo_from_key


@dataclass(slots=True)
class CacheSettings:
    """Cache configuration resolved from application settings."""

    redis_url: str
    key_prefix: str
    code_ttl_seconds: int
    search_ttl_seconds: int


def resolve_cache_settings() -> CacheSettings:
    """Resolve cache settings from app config."""
    settings = get_settings()
    return CacheSettings(
        redis_url=settings.redis_url,
        key_prefix=settings.cache_key_prefix.strip(":"),
        code_ttl_seconds=settings.cache_code_ttl_seconds,
        search_ttl_seconds=settings.cache_search_ttl_seconds,
    )


def _prefix_key(key: str, key_prefix: str) -> str:
    if not key_prefix:
        return key
    return f"{key_prefix}:{key}"


def build_catalog_code_key(codigo: str, *, key_prefix: str = "") -> str:
    """Build key for lookup by code: `codigo:{codigo}`."""
    return _prefix_key(f"codigo:{str(codigo).strip()}", key_prefix)


def build_search_hash(q: str, tipo: str | None, page: int, limit: int) -> str:
    """Build deterministic hash for `q+tipo+page+limit`."""
    raw = f"{q}|{tipo or ''}|{page}|{limit}".encode("utf-8")
    return hashlib.md5(raw).hexdigest()


def build_catalog_search_key(
    q: str,
    tipo: str | None,
    page: int,
    limit: int,
    *,
    key_prefix: str = "",
) -> str:
    """Build key for search lookup: `search:{hash}`."""
    return _prefix_key(f"search:{build_search_hash(q, tipo, page, limit)}", key_prefix)


_redis_client: AsyncRedis | None = None


def get_redis_client() -> AsyncRedis:
    """Return a singleton async Redis client."""
    global _redis_client
    if _redis_client is None:
        _redis_client = AsyncRedis.from_url(resolve_cache_settings().redis_url, decode_responses=False)
    return _redis_client


class CacheService:
    """High-level async cache service."""

    def __init__(self, client: AsyncRedis | None = None) -> None:
        self._settings = resolve_cache_settings()
        self._client = client or get_redis_client()

    @property
    def code_ttl_seconds(self) -> int:
        """Default TTL for code cache entries."""
        return self._settings.code_ttl_seconds

    @property
    def search_ttl_seconds(self) -> int:
        """Default TTL for search cache entries."""
        return self._settings.search_ttl_seconds

    def code_key(self, codigo: str) -> str:
        """Return cache key for a code lookup."""
        return build_catalog_code_key(codigo, key_prefix=self._settings.key_prefix)

    def search_key(self, q: str, *, tipo: str | None, page: int, limit: int) -> str:
        """Return cache key for a search lookup."""
        return build_catalog_search_key(q, tipo, page, limit, key_prefix=self._settings.key_prefix)

    async def get(self, key: str) -> dict[str, Any] | None:
        """Get JSON payload from Redis."""
        payload = await self._client.get(key)
        if payload is None:
            record_cache_miss(resolve_cache_tipo_from_key(key, key_prefix=self._settings.key_prefix))
            return None
        record_cache_hit(resolve_cache_tipo_from_key(key, key_prefix=self._settings.key_prefix))
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return orjson.loads(payload)

    async def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 3600) -> None:
        """Set JSON payload in Redis with TTL."""
        await self._client.set(key, orjson.dumps(value), ex=ttl_seconds)

    async def delete(self, key: str) -> None:
        """Delete one key from Redis."""
        await self._client.delete(key)

    async def delete_pattern(self, pattern: str) -> int:
        """Delete keys matching pattern, returning deleted count."""
        deleted = 0
        keys: list[str] = []
        async for key in self._client.scan_iter(match=pattern):
            keys.append(key.decode("utf-8") if isinstance(key, bytes) else str(key))
            if len(keys) >= 500:
                deleted += int(await self._client.delete(*keys))
                keys.clear()
        if keys:
            deleted += int(await self._client.delete(*keys))
        return deleted

    async def health_check(self) -> bool:
        """Return whether Redis is reachable."""
        try:
            return bool(await self._client.ping())
        except RedisError:
            return False

