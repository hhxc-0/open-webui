from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from open_webui.internal.db import Base, get_async_db_context
from open_webui.models.config import Config
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import Column, ForeignKey, Text, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

CONFIG_KEY = 'openai.key_pools'
PROTECTED = 'protected'
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TokenLimit = Annotated[int, Field(strict=True, gt=0)]


class SharedKey(BaseModel):
    id: UUID
    api_key: NonEmpty = Field(repr=False)
    admin_key: NonEmpty = Field(repr=False)
    project_id: NonEmpty
    high_limit: TokenLimit = 1_000_000
    low_limit: TokenLimit = 10_000_000


class KeyPool(BaseModel):
    id: UUID
    name: NonEmpty
    shared_keys: list[SharedKey]
    protected_key: NonEmpty = Field(repr=False)

    @model_validator(mode='after')
    def unique_rows(self):
        if len({row.id for row in self.shared_keys}) != len(self.shared_keys):
            raise ValueError('Shared key IDs must be unique within a pool')
        return self


async def get_key_pools() -> dict[str, KeyPool]:
    pools = [KeyPool.model_validate(pool) for pool in await Config.get(CONFIG_KEY, []) or []]
    return {str(pool.id): pool for pool in pools}


class ChatKeyAssignment(Base):
    __tablename__ = 'chat_openai_key_assignment'

    chat_id = Column(Text, ForeignKey('chat.id', ondelete='CASCADE'), primary_key=True)
    pool_id = Column(Text, primary_key=True)
    row_id = Column(Text, nullable=False)


async def get_saved_assignment(chat_id: str, pool_id: str) -> str | None:
    async with get_async_db_context() as db:
        return await db.scalar(
            select(ChatKeyAssignment.row_id).where(
                ChatKeyAssignment.chat_id == chat_id, ChatKeyAssignment.pool_id == pool_id
            )
        )


async def set_saved_assignment(chat_id: str, pool_id: str, previous: str | None, row_id: str) -> bool:
    from open_webui.models.chats import Chat

    async with get_async_db_context() as db:
        insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
        statement = insert(ChatKeyAssignment).from_select(
            ['chat_id', 'pool_id', 'row_id'],
            select(Chat.id, literal(pool_id), literal(row_id)).where(Chat.id == chat_id),
        )
        index = [ChatKeyAssignment.chat_id, ChatKeyAssignment.pool_id]
        if previous is None:
            statement = statement.on_conflict_do_nothing(index_elements=index)
        else:
            statement = statement.on_conflict_do_update(
                index_elements=index, set_={'row_id': row_id}, where=ChatKeyAssignment.row_id == previous
            )
        result = await db.execute(statement.returning(ChatKeyAssignment.row_id))
        updated = result.scalar_one_or_none() is not None
        if not updated and await db.scalar(select(Chat.id).where(Chat.id == chat_id)) is None:
            raise HTTPException(404, 'Chat not found')
        await db.commit()
        return updated
