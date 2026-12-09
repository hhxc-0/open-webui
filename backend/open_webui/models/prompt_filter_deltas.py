"""Per-account cache of edits for a saved attachment."""

from open_webui.internal.db import Base, get_async_db_context
from sqlalchemy import Column, ForeignKey, JSON, Text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert


class PromptFilterDelta(Base):
    __tablename__ = 'prompt_filter_delta'

    user_id = Column(Text, ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
    source_key = Column(Text, primary_key=True)
    content_digest = Column(Text, nullable=False)
    rule_revision = Column(Text, nullable=False)
    edits = Column(JSON, nullable=False)


async def read_delta(user_id, source_key, content_digest, rule_revision):
    async with get_async_db_context() as db:
        row = await db.get(PromptFilterDelta, (user_id, source_key))
        if row and row.content_digest == content_digest and row.rule_revision == rule_revision:
            return row.edits
        return None


async def write_delta(user_id, source_key, content_digest, rule_revision, edits):
    async with get_async_db_context() as db:
        insert = postgres_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
        values = dict(content_digest=content_digest, rule_revision=rule_revision, edits=edits)
        statement = insert(PromptFilterDelta).values(user_id=user_id, source_key=source_key, **values)
        await db.execute(statement.on_conflict_do_update(index_elements=['user_id', 'source_key'], set_=values))
        await db.commit()
