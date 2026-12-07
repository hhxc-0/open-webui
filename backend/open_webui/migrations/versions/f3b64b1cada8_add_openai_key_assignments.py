"""Add persistent OpenAI key pool assignments per chat.

Revision ID: f3b64b1cada8
Revises: 5e7a2c9d4b13
"""

import sqlalchemy as sa
from alembic import op

revision = 'f3b64b1cada8'
down_revision = '5e7a2c9d4b13'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'chat_openai_key_assignment',
        sa.Column('chat_id', sa.Text(), sa.ForeignKey('chat.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('pool_id', sa.Text(), primary_key=True),
        sa.Column('row_id', sa.Text(), nullable=False),
    )
    # SQLite installations can have foreign-key enforcement disabled.
    if op.get_bind().dialect.name == 'sqlite':
        op.execute(
            'CREATE TRIGGER delete_chat_openai_key_assignment AFTER DELETE ON chat '
            'BEGIN DELETE FROM chat_openai_key_assignment WHERE chat_id = OLD.id; END'
        )


def downgrade():
    if op.get_bind().dialect.name == 'sqlite':
        op.execute('DROP TRIGGER delete_chat_openai_key_assignment')
    op.drop_table('chat_openai_key_assignment')
