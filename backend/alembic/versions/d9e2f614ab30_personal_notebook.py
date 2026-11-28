"""Account-scoped personal notebook exclusions."""

import sqlalchemy as sa

from alembic import op

revision = "d9e2f614ab30"
down_revision = "c4d5e6f70819"
branch_labels = None
depends_on = None


def upgrade():
    for table, column, parent in (
        ("notebook_card_exclusions", "entry_id", "vocabulary_entries"),
        ("notebook_collection_exclusions", "collection_id", "collections"),
    ):
        op.create_table(
            table,
            sa.Column(
                "account_id",
                sa.Uuid(),
                sa.ForeignKey("accounts.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                column,
                sa.Uuid(),
                sa.ForeignKey(f"{parent}.id", ondelete="CASCADE"),
                primary_key=True,
            ),
        )
        op.create_index(f"ix_{table}_{column}", table, [column])
        op.execute(
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lexi_app') "
            f"THEN GRANT SELECT, INSERT, DELETE ON public.{table} TO lexi_app; "
            "END IF; END $$"
        )


def downgrade():
    op.drop_table("notebook_collection_exclusions")
    op.drop_table("notebook_card_exclusions")
