from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from app.repositories.postgres_repo import CatalogoPostgresRepository


def _make_execute_result(*, first_value: object | None = None, all_values: list[object] | None = None) -> Mock:
    scalars = Mock()
    scalars.first.return_value = first_value
    scalars.all.return_value = all_values or []

    result = Mock()
    result.scalars.return_value = scalars
    return result


def _compiled_sql(statement: object) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.unit
async def test_get_by_codigo_existente() -> None:
    session = AsyncMock()
    expected = object()
    session.execute = AsyncMock(return_value=_make_execute_result(first_value=expected))
    repo = CatalogoPostgresRepository(session)

    result = await repo.get_by_codigo(" 17302 ", " catmat ")

    assert result is expected
    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    sql = _compiled_sql(statement).upper()
    assert "CODIGO = '17302'" in sql
    assert "TIPO = 'CATMAT'" in sql


@pytest.mark.unit
async def test_get_by_codigo_inexistente() -> None:
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_make_execute_result())
    repo = CatalogoPostgresRepository(session)

    result = await repo.get_by_codigo("1002", "CATSER")

    assert result is None
    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    sql = _compiled_sql(statement).upper()
    assert "CODIGO = '1002'" in sql
    assert "TIPO = 'CATSER'" in sql


@pytest.mark.unit
async def test_get_by_codigo_coexistencia_mesmo_codigo_tipos_diferentes() -> None:
    session = AsyncMock()
    catmat = object()
    catser = object()
    session.execute = AsyncMock(
        side_effect=[
            _make_execute_result(first_value=catmat),
            _make_execute_result(first_value=catser),
        ]
    )
    repo = CatalogoPostgresRepository(session)

    result_catmat = await repo.get_by_codigo("17302", "CATMAT")
    result_catser = await repo.get_by_codigo("17302", "CATSER")

    assert result_catmat is catmat
    assert result_catser is catser
    statements = [call.args[0] for call in session.execute.await_args_list]
    sql_catmat = _compiled_sql(statements[0]).upper()
    sql_catser = _compiled_sql(statements[1]).upper()
    assert "CODIGO = '17302'" in sql_catmat
    assert "TIPO = 'CATMAT'" in sql_catmat
    assert "TIPO = 'CATSER'" in sql_catser


@pytest.mark.unit
async def test_upsert_insere_novos() -> None:
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_make_execute_result(all_values=["1001", "1002"]))
    repo = CatalogoPostgresRepository(session)
    items = [
        {"codigo": "1001", "descricao": "Cadeira ergonomica", "tipo": "CATMAT"},
        {"codigo": "1002", "descricao": "Mesa de escritorio", "tipo": "CATMAT"},
    ]

    result = await repo.upsert(items)

    assert result == 2
    statement = session.execute.await_args.args[0]
    assert len(statement._multi_values[0]) == 2


@pytest.mark.unit
async def test_upsert_atualiza_existentes() -> None:
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_make_execute_result(all_values=["1001", "1002"]))
    repo = CatalogoPostgresRepository(session)
    items = [
        {"codigo": "1001", "descricao": "Descricao antiga", "tipo": "CATMAT"},
        {"codigo": "1001", "descricao": "Descricao atualizada", "tipo": "CATMAT"},
        {"codigo": "1002", "descricao": "Outro item", "tipo": "CATMAT"},
    ]

    result = await repo.upsert(items)

    assert result == 2
    statement = session.execute.await_args.args[0]
    rows = statement._multi_values[0]
    assert len(rows) == 2
    assert rows[0]["codigo"] == "1001"
    assert rows[0]["descricao"] == "Descricao atualizada"
    assert rows[1]["codigo"] == "1002"


@pytest.mark.unit
async def test_upsert_coexistencia_mesmo_codigo_tipos_diferentes() -> None:
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_make_execute_result(all_values=["17302", "17302"]))
    repo = CatalogoPostgresRepository(session)
    items = [
        {"codigo": "17302", "descricao": "Papel kraft reciclado", "tipo": "CATMAT"},
        {"codigo": "17302", "descricao": "Servico de fornecimento de papel", "tipo": "CATSER"},
    ]

    result = await repo.upsert(items)

    assert result == 2
    statement = session.execute.await_args.args[0]
    rows = statement._multi_values[0]
    assert len(rows) == 2
    assert rows[0]["codigo"] == "17302"
    assert rows[0]["tipo"] == "CATMAT"
    assert rows[1]["codigo"] == "17302"
    assert rows[1]["tipo"] == "CATSER"
