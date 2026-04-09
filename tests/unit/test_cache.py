from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, Mock

import pytest

from app.cache import CacheService, orjson


@pytest.mark.unit
async def test_set_e_get() -> None:
    client = AsyncMock()
    payload = {"codigo": "1001", "descricao": "Cadeira ergonomica"}
    service = CacheService(client=client)

    key = service.code_key("1001")
    await service.set(key, payload, ttl_seconds=60)

    client.set.assert_awaited_once()
    set_args = client.set.await_args
    assert set_args.args[0] == key
    assert orjson.loads(set_args.args[1]) == payload
    assert set_args.kwargs["ex"] == 60

    client.get.return_value = set_args.args[1]
    assert await service.get(key) == payload


@pytest.mark.unit
async def test_get_inexistente() -> None:
    client = AsyncMock()
    client.get.return_value = None
    service = CacheService(client=client)

    assert await service.get("codigo:1001") is None
    client.get.assert_awaited_once_with("codigo:1001")


@pytest.mark.unit
async def test_delete_pattern() -> None:
    async def _scan_iter() -> AsyncIterator[object]:
        yield b"codigo:1001"
        yield "codigo:1002"

    client = AsyncMock()
    client.scan_iter = Mock(return_value=_scan_iter())
    client.delete.return_value = 2
    service = CacheService(client=client)

    deleted = await service.delete_pattern("codigo:*")

    assert deleted == 2
    client.delete.assert_awaited_once_with("codigo:1001", "codigo:1002")
