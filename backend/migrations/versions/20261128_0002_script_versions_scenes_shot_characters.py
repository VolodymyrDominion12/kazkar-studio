"""script versions scenes shot characters

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28 12:45:10.157868

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: str | Sequence[str] | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('scenes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('episode_id', sa.Integer(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('location_id', sa.Integer(), nullable=True),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('shot_seq', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['episode_id'], ['episodes.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['location_id'], ['locations.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('script_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('episode_id', sa.Integer(), nullable=False),
    sa.Column('text_md', sa.Text(), nullable=False),
    sa.Column('source', sa.String(length=10), nullable=False),
    sa.Column('idea', sa.Text(), nullable=False),
    sa.Column('age_check', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['episode_id'], ['episodes.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('shot_characters',
    sa.Column('shot_id', sa.Integer(), nullable=False),
    sa.Column('character_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['character_id'], ['characters.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['shot_id'], ['shots.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('shot_id', 'character_id')
    )
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('result', sa.JSON(), nullable=False, server_default='{}'))
        batch_op.add_column(sa.Column('episode_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_jobs_episode_id', 'episodes', ['episode_id'], ['id'], ondelete='CASCADE'
        )

    with op.batch_alter_table('shots', schema=None) as batch_op:
        batch_op.add_column(sa.Column('scene_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('dialogue', sa.Text(), nullable=False, server_default=''))
        batch_op.create_foreign_key(
            'fk_shots_scene_id', 'scenes', ['scene_id'], ['id'], ondelete='CASCADE'
        )

    # Бази, створені першою редакцією 0001, мали ці FK без ON DELETE — виправляємо (лише PG;
    # SQLite-бази тестів завжди створюються з поточної 0001).
    if op.get_bind().dialect.name == 'postgresql':
        for table, col, ref, name in [
            ('cost_entries', 'episode_id', 'episodes', 'cost_entries_episode_id_fkey'),
            ('cost_entries', 'job_id', 'jobs', 'cost_entries_job_id_fkey'),
            ('provenance', 'shot_id', 'shots', 'provenance_shot_id_fkey'),
        ]:
            op.drop_constraint(name, table, type_='foreignkey')
            op.create_foreign_key(name, table, ref, [col], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('shots', schema=None) as batch_op:
        batch_op.drop_constraint('fk_shots_scene_id', type_='foreignkey')
        batch_op.drop_column('dialogue')
        batch_op.drop_column('scene_id')

    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.drop_constraint('fk_jobs_episode_id', type_='foreignkey')
        batch_op.drop_column('episode_id')
        batch_op.drop_column('result')

    op.drop_table('shot_characters')
    op.drop_table('script_versions')
    op.drop_table('scenes')
