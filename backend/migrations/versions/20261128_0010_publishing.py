"""publish_accounts, publications, api_quota (spec 009)

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-28 23:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: str | Sequence[str] | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'publish_accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('provider', sa.String(length=30), nullable=False),
        sa.Column('channel_id', sa.String(length=100), nullable=False),
        sa.Column('channel_title', sa.String(length=200), nullable=False),
        sa.Column('token_ref', sa.String(length=500), nullable=False),
        sa.Column('oauth_state', sa.String(length=100), nullable=False),
        sa.Column('connected_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('provider'),
    )
    op.create_table(
        'publications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('episode_id', sa.Integer(), nullable=False),
        sa.Column('short_id', sa.Integer(), nullable=True),
        sa.Column('provider', sa.String(length=30), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('language', sa.String(length=10), nullable=False),
        sa.Column('category_id', sa.String(length=10), nullable=False),
        sa.Column('made_for_kids', sa.Boolean(), nullable=True),
        sa.Column('synthetic', sa.Boolean(), nullable=True),
        sa.Column('privacy', sa.String(length=10), nullable=False),
        sa.Column('publish_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('playlist_id', sa.String(length=100), nullable=False),
        sa.Column('thumbnail_asset_id', sa.Integer(), nullable=True),
        sa.Column('thumbnail_source', sa.String(length=20), nullable=False),
        sa.Column('video_asset_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('progress', sa.Float(), nullable=False),
        sa.Column('video_id', sa.String(length=50), nullable=False),
        sa.Column('upload_session', sa.Text(), nullable=False),
        sa.Column('remote', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['episode_id'], ['episodes.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['short_id'], ['shorts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['thumbnail_asset_id'], ['assets.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['video_asset_id'], ['assets.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'api_quota',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('provider', sa.String(length=30), nullable=False),
        sa.Column('day', sa.String(length=10), nullable=False),
        sa.Column('method', sa.String(length=50), nullable=False),
        sa.Column('units', sa.Integer(), nullable=False),
        sa.Column('publication_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(['publication_id'], ['publications.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_api_quota_day', 'api_quota', ['provider', 'day'])


def downgrade() -> None:
    op.drop_index('ix_api_quota_day', table_name='api_quota')
    op.drop_table('api_quota')
    op.drop_table('publications')
    op.drop_table('publish_accounts')
