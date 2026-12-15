"""broker credential: encrypted API key

Revision ID: a1f3c9d2e7b4
Revises: 07cc81443f6f
Create Date: 2026-12-15 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a1f3c9d2e7b4"
down_revision: str | None = "07cc81443f6f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("broker_credentials") as batch_op:
        batch_op.add_column(sa.Column("api_key_enc", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("broker_credentials") as batch_op:
        batch_op.drop_column("api_key_enc")
