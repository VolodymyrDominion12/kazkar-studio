"""ledger accounts budget

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28 13:57:47.923565

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0006'
down_revision: str | Sequence[str] | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


SEED = [
    ("anthropic", "Anthropic Claude", "llm", "api", True, [], "Сценарій, шоти, вікова перевірка"),
    ("elevenlabs", "ElevenLabs", "tts", "free", False, [],
     "Free — некомерційно; від Starter ($6) — комерційно. Змініть тариф після оплати."),
    ("respeecher", "Respeecher", "tts", "", True, [], "UA Speech-to-Speech (v1)"),
    ("piper", "Piper / ukrainian-tts", "tts", "", False, [], "GPL v3 — перевірити перед використанням"),
    ("upload", "Власні файли автора", "any", "own", True, [], "Ескізи, записи голосу, музика"),
    ("ffmpeg", "FFmpeg (похідні рендери)", "render", "", True, [],
     "Ліцензія рендера визначається вхідними асетами"),
    ("fake", "Fake (тести)", "any", "test", False, [], "Плейсхолдери — не для публікації"),
    ("fal", "fal.ai (агрегатор)", "image", "pay-as-you-go", True, [],
     "Статус конкретної моделі — у журналі (Klein 4B ✅, FLUX dev ❌)"),
    ("gemini", "Google Gemini / Nano Banana", "image", "api", True, [], "До 14 референсів"),
    ("ideogram-open", "Ideogram 4 (відкриті ваги)", "image", "", False, [], "Хмара ✅, відкриті ваги ❌"),
    ("kling", "Kling 3.0 / 4.0", "video", "standard", True, [], "Платні ✅ · Basic ❌"),
    ("seedance", "Seedance 2.5", "video", "", True, [], "~$0.14–0.30/с 720p"),
    ("veo", "Google Veo 3.1", "video", "ai-pro", True, [], "Платні ✅ · безкоштовні ⚠️"),
    ("wan", "Wan 3.0 / 2.2", "video", "", True, [], "Wan 2.2 — Apache 2.0"),
    ("ltx", "LTX-2.x", "video", "", True, [], "✅ до $10M доходу"),
    ("minimax-h3", "MiniMax H3 (open)", "video", "", False, ["EU", "US", "UK", "KR"],
     "Територіальні заборони"),
    ("hunyuanvideo", "HunyuanVideo 1.5", "video", "", False, ["EU", "US", "UK", "KR"],
     "Територіальні заборони"),
    ("pika", "Pika", "video", "free", False, [], "Free ❌"),
    ("ace-step", "ACE-Step 1.5", "music", "", True, [], "MIT"),
    ("suno", "Suno v6", "music", "pro", True, [], "Pro ✅ · Free ❌"),
    ("udio", "Udio", "music", "", False, [], "Завантаження вимкнено"),
]


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('budget_settings',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('monthly_limit_usd', sa.Float(), nullable=False),
    sa.Column('episode_limit_usd', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('provider_accounts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('provider', sa.String(length=50), nullable=False),
    sa.Column('title', sa.String(length=100), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('plan', sa.String(length=50), nullable=False),
    sa.Column('commercial_ok', sa.Boolean(), nullable=False),
    sa.Column('territory_restrictions', sa.JSON(), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider')
    )
    with op.batch_alter_table('cost_entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('asset_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_cost_entries_asset_id', 'assets', ['asset_id'], ['id'],
                                    ondelete='SET NULL')

    with op.batch_alter_table('provenance', schema=None) as batch_op:
        batch_op.add_column(sa.Column('plan', sa.String(length=50), nullable=False,
                                      server_default=''))
        batch_op.add_column(sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))


    # FR-010-06: початкові дані з docs/PROVIDERS.md (листопад 2026). Тариф і статус — редагуються.
    accounts = sa.table(
        'provider_accounts',
        sa.column('provider', sa.String), sa.column('title', sa.String),
        sa.column('kind', sa.String), sa.column('plan', sa.String),
        sa.column('commercial_ok', sa.Boolean), sa.column('territory_restrictions', sa.JSON),
        sa.column('notes', sa.Text),
    )
    op.bulk_insert(accounts, [
        {'provider': p, 'title': t, 'kind': k, 'plan': plan, 'commercial_ok': ok,
         'territory_restrictions': terr, 'notes': notes}
        for p, t, k, plan, ok, terr, notes in SEED
    ])



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('provenance', schema=None) as batch_op:
        batch_op.drop_column('created_at')
        batch_op.drop_column('plan')

    with op.batch_alter_table('cost_entries', schema=None) as batch_op:
        batch_op.drop_constraint('fk_cost_entries_asset_id', type_='foreignkey')
        batch_op.drop_column('asset_id')

    op.drop_table('provider_accounts')
    op.drop_table('budget_settings')
