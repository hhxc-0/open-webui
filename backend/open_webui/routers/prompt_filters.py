"""Authenticated delta lookup and update for the personal Filters page."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from open_webui.models.prompt_filter_deltas import read_delta, write_delta
from open_webui.utils.auth import get_verified_user
from open_webui.utils.prompt_filter_files import (
    FileSource,
    apply_delta,
    personal_prompt_filters,
    read_file_snapshot,
    stale_delta,
)
from pydantic import BaseModel, StrictInt

router = APIRouter()


class SaveDelta(BaseModel):
    source: FileSource
    digest: str
    revision: str
    edits: list[tuple[StrictInt, StrictInt, str]]


@router.post('/files/resolve')
async def resolve(source: FileSource, request: Request, response: Response, user=Depends(get_verified_user)):
    response.headers['Cache-Control'] = 'no-store'
    filters = personal_prompt_filters(user)
    if not filters.rules or not filters.filterTextFiles:
        return {'eligible': False}
    original = await read_file_snapshot(request, user, source)
    if original is None:
        return {'eligible': False}
    digest = original.digest
    edits = await read_delta(user.id, source.key, digest, filters.revision)
    if edits is not None:
        try:
            apply_delta(original.content, edits, filters.replacements)
            return {'eligible': True, 'count': len(edits), 'revision': filters.revision}
        except ValueError:
            pass
    return {'eligible': True, 'text': original.content.decode('utf-8'), 'digest': digest, 'revision': filters.revision}


@router.put('/files/delta')
async def update(form: SaveDelta, request: Request, user=Depends(get_verified_user)):
    filters = personal_prompt_filters(user)
    if not filters.filterTextFiles or not filters.rules or filters.revision != form.revision:
        raise stale_delta(form.source)
    original = await read_file_snapshot(request, user, form.source)
    if original is None or original.digest != form.digest:
        raise stale_delta(form.source)
    try:
        apply_delta(original.content, form.edits, filters.replacements)
    except ValueError as error:
        raise HTTPException(422, 'Invalid prompt filter delta') from error
    await write_delta(user.id, form.source.key, form.digest, form.revision, form.edits)
    return {'count': len(form.edits)}
