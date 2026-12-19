"""Create the Shazam-button setting if it is not already present.

Revision ID: 20261218_000011
Revises: 20260726_000010

Existing deployments may have added this field manually. Do not overwrite
those preferences when reconciling the Alembic revision.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261218_000011"
down_revision = "20260726_000010"
branch_labels = None
depends_on = None


def _has_music_button() -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(column["name"] == "music_button" for column in inspector.get_columns("settings"))


def upgrade() -> None:
    if not _has_music_button():
        op.add_column(
            "settings",
            sa.Column("music_button", sa.Text(), server_default="off", nullable=False),
        )


def downgrade() -> None:
    if _has_music_button():
        op.drop_column("settings", "music_button")
