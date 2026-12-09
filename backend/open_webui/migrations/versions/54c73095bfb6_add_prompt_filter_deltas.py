"""add prompt filter deltas

Revision ID: 54c73095bfb6
Revises: f3b64b1cada8
"""

import sqlalchemy as sa
from alembic import op

revision = '54c73095bfb6'
down_revision = 'f3b64b1cada8'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'prompt_filter_delta',
        sa.Column('user_id', sa.Text(), sa.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('source_key', sa.Text(), primary_key=True),
        sa.Column('content_digest', sa.Text(), nullable=False),
        sa.Column('rule_revision', sa.Text(), nullable=False),
        sa.Column('edits', sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table('prompt_filter_delta')
