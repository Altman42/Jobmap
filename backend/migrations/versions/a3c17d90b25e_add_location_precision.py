"""add location_precision to events

Revision ID: a3c17d90b25e
Revises: f44580082084
Create Date: 2026-07-29 22:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3c17d90b25e'
down_revision: Union[str, None] = 'f44580082084'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('events', sa.Column('location_precision', sa.String(length=16), nullable=True))
    op.create_index(op.f('ix_events_location_precision'), 'events',
                    ['location_precision'], unique=False)

    # Deliberately NOT backfilled to "city".
    #
    # Every row written before this column existed came from a path that
    # dropped anything it couldn't place at city level, so "city" would be
    # *probably* right -- but "probably right" is exactly the kind of quiet
    # guess this column was added to prevent. NULL means "unknown precision",
    # which is true, and the API reports it as such. Rows re-ingested after
    # this migration will set it honestly on their own.


def downgrade() -> None:
    op.drop_index(op.f('ix_events_location_precision'), table_name='events')
    op.drop_column('events', 'location_precision')
