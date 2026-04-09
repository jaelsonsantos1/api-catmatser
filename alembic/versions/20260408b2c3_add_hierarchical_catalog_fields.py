"""Add hierarchical catalog fields and composite primary key.

Revision ID: 20260408b2c3
Revises: 20260408a1b2
Create Date: 2026-04-08 00:00:01.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "20260408b2c3"
down_revision = "20260408a1b2"
branch_labels = None
depends_on = None


TABLE_NAME = "catalogo"
PRIMARY_KEY_NAME = "catalogo_pkey"
CODIGO_GRUPO_INDEX_NAME = "ix_catalogo_codigo_grupo"


def upgrade() -> None:
    op.add_column(TABLE_NAME, sa.Column("codigo_grupo", sa.String(length=20), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("nome_grupo", sa.Text(), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("codigo_classe", sa.String(length=20), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("nome_classe", sa.Text(), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("codigo_pdm", sa.String(length=20), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("nome_pdm", sa.Text(), nullable=True))
    op.add_column(TABLE_NAME, sa.Column("codigo_ncm", sa.String(length=20), nullable=True))

    op.drop_constraint(PRIMARY_KEY_NAME, TABLE_NAME, type_="primary")
    op.create_primary_key(PRIMARY_KEY_NAME, TABLE_NAME, ["codigo", "tipo"])

    op.create_index(CODIGO_GRUPO_INDEX_NAME, TABLE_NAME, ["codigo_grupo"], unique=False)
    op.drop_column(TABLE_NAME, "unidade")


def downgrade() -> None:
    op.add_column(TABLE_NAME, sa.Column("unidade", sa.String(length=100), nullable=True))
    op.drop_index(CODIGO_GRUPO_INDEX_NAME, table_name=TABLE_NAME)

    op.drop_constraint(PRIMARY_KEY_NAME, TABLE_NAME, type_="primary")
    # If mixed-type duplicates exist after using composite PK, keep one row per
    # codigo so the legacy single-column PK can be restored.
    op.execute(
        """
        DELETE FROM catalogo c
        USING catalogo d
        WHERE c.codigo = d.codigo
          AND c.ctid < d.ctid
        """
    )
    op.create_primary_key(PRIMARY_KEY_NAME, TABLE_NAME, ["codigo"])

    op.drop_column(TABLE_NAME, "codigo_ncm")
    op.drop_column(TABLE_NAME, "nome_pdm")
    op.drop_column(TABLE_NAME, "codigo_pdm")
    op.drop_column(TABLE_NAME, "nome_classe")
    op.drop_column(TABLE_NAME, "codigo_classe")
    op.drop_column(TABLE_NAME, "nome_grupo")
    op.drop_column(TABLE_NAME, "codigo_grupo")
