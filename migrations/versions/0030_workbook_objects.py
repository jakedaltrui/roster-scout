"""Add private PostgreSQL workbook storage."""

import sqlalchemy as sa
from alembic import op


revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workbook_objects",
        sa.Column("storage_key", sa.Text(), primary_key=True),
        sa.Column("payload", sa.LargeBinary(), nullable=False),
    )


def downgrade():
    op.drop_table("workbook_objects")
