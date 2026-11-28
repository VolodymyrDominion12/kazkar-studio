"""timelines, series_templates, takes.post_asset_id (spec 007)

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28 18:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0008'
down_revision: str | Sequence[str] | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'timelines',
        sa.Column('episode_id', sa.Integer(), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('otio', sa.JSON(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['episode_id'], ['episodes.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('episode_id'),
    )
    op.create_table(
        'series_templates',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('series_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('asset_id', sa.Integer(), nullable=False),
        sa.Column('duration_s', sa.Float(), nullable=False),
        sa.Column('has_audio', sa.Boolean(), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['assets.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['series_id'], ['series.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('series_id', 'kind', name='uq_series_templates_kind'),
    )
    with op.batch_alter_table('takes') as b:
        b.add_column(sa.Column('post_asset_id', sa.Integer(), nullable=True))
        b.create_foreign_key('fk_takes_post_asset_id', 'assets', ['post_asset_id'], ['id'],
                             ondelete='SET NULL')


def downgrade() -> None:
    with op.batch_alter_table('takes') as b:
        b.drop_constraint('fk_takes_post_asset_id', type_='foreignkey')
        b.drop_column('post_asset_id')
    op.drop_table('series_templates')
    op.drop_table('timelines')
