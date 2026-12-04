"""Identify PEARatings snapshots independently from NCAA HTML snapshots."""

from alembic import op


revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_report_snapshots_collection_contract_version"
_TABLE = "report_snapshots"
_NCAA = "'legacy-core-v1', 'quick-season-v1', 'phase3-detailed-v1'"


def _replace_constraint(versions):
    op.drop_constraint(_CONSTRAINT, _TABLE, type_="check")
    op.create_check_constraint(
        _CONSTRAINT, _TABLE, f"collection_contract_version IN ({versions})"
    )


def upgrade():
    _replace_constraint(_NCAA + ", 'pearatings-season-v1', 'pearatings-detailed-v1'")


def downgrade():
    op.execute("SET LOCAL roster_scout.retention_purge = 'on'")
    op.execute("""
        UPDATE report_snapshots
        SET collection_contract_version = CASE collection_contract_version
            WHEN 'pearatings-season-v1' THEN 'quick-season-v1'
            ELSE 'phase3-detailed-v1'
        END
        WHERE collection_contract_version IN (
            'pearatings-season-v1', 'pearatings-detailed-v1'
        )
    """)
    _replace_constraint(_NCAA)
