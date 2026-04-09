"""Initial catalogo schema.

Revision ID: 20260408a1b2
Revises: 
Create Date: 2026-04-08 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "20260408a1b2"
down_revision = None
branch_labels = None
depends_on = None


TABLE_NAME = "catalogo"
TRIGGER_NAME = "updated_at"
FUNCTION_NAME = "set_catalogo_atualizado_em"
TRGM_INDEX_NAME = "ix_catalogo_descricao_trgm"
TIPO_INDEX_NAME = "ix_catalogo_tipo"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        TABLE_NAME,
        sa.Column("codigo", sa.String(length=20), primary_key=True, nullable=False),
        sa.Column("descricao", sa.Text(), nullable=False),
        sa.Column("tipo", sa.String(length=10), nullable=False),
        sa.Column("unidade", sa.String(length=100), nullable=True),
        sa.Column(
            "status",
            sa.String(length=10),
            nullable=False,
            server_default=sa.text("'ativo'"),
        ),
        sa.Column(
            "criado_em",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_index(TIPO_INDEX_NAME, TABLE_NAME, ["tipo"], unique=False)
    op.create_index(
        TRGM_INDEX_NAME,
        TABLE_NAME,
        ["descricao"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"descricao": "gin_trgm_ops"},
    )

    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {FUNCTION_NAME}()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            NEW.atualizado_em = NOW();
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER {TRIGGER_NAME}
        BEFORE UPDATE ON {TABLE_NAME}
        FOR EACH ROW
        EXECUTE FUNCTION {FUNCTION_NAME}();
        """
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON {TABLE_NAME}")
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION_NAME}()")
    op.drop_index(TRGM_INDEX_NAME, table_name=TABLE_NAME)
    op.drop_index(TIPO_INDEX_NAME, table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
