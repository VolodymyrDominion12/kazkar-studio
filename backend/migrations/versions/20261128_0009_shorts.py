"""shorts, series.format/subtitle_style, shots.favorite (spec 008)

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28 21:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'shorts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('episode_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('start_s', sa.Float(), nullable=False),
        sa.Column('end_s', sa.Float(), nullable=False),
        sa.Column('crop', sa.JSON(), nullable=False),
        sa.Column('subtitles', sa.Boolean(), nullable=False),
        sa.Column('endcard_text', sa.String(length=200), nullable=False),
        sa.Column('endcard_s', sa.Float(), nullable=False),
        sa.Column('related_episode_id', sa.Integer(), nullable=True),
        sa.Column('related_video', sa.String(length=200), nullable=False),
        sa.Column('source', sa.String(length=20), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('asset_id', sa.Integer(), nullable=True),
        sa.Column('rendered', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['episode_id'], ['episodes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['related_episode_id'], ['episodes.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['asset_id'], ['assets.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('series') as b:
        b.add_column(sa.Column('format', sa.String(length=10), nullable=False,
                               server_default='episodes'))
        b.add_column(sa.Column('subtitle_style', sa.JSON(), nullable=False,
                               server_default='{}'))
    with op.batch_alter_table('shots') as b:
        b.add_column(sa.Column('favorite', sa.Boolean(), nullable=False,
                               server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('shots') as b:
        b.drop_column('favorite')
    with op.batch_alter_table('series') as b:
        b.drop_column('subtitle_style')
        b.drop_column('format')
    op.drop_table('shorts')
