"""Verify and apply browser-computed text edits without storing a filtered file."""

import asyncio
import hashlib
import json
import mimetypes
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

FILTER_VERSION = 1
TEXT_EXTENSIONS = {'.txt', '.md', '.csv', '.json', '.js', '.ts', '.css', '.html', '.xml', '.yaml', '.yml', '.rtf'}


class PromptFilterRule(BaseModel):
    id: str = Field(min_length=1)
    pattern: str = Field(min_length=1)
    mode: Literal['plain', 'words', 'escapes', 'regex']
    caseSensitive: bool
    replacement: str | None = None


class PromptFilterSettings(BaseModel):
    scope: Literal['external', 'all'] = 'external'
    defaultReplacement: str = '[redacted]'
    filterTextFiles: bool = False
    rules: list[PromptFilterRule] = Field(default_factory=list)

    @model_validator(mode='after')
    def unique_rules(self):
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError('Duplicate prompt filter ID')
        return self

    @property
    def revision(self):
        payload = [
            FILTER_VERSION,
            self.defaultReplacement,
            [[rule.id, rule.pattern, rule.mode, rule.caseSensitive, rule.replacement] for rule in self.rules],
        ]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

    @property
    def replacements(self):
        return {rule.id: self.defaultReplacement if rule.replacement is None else rule.replacement for rule in self.rules}


def personal_prompt_filters(user):
    settings = user.settings.ui if user.settings else {}
    return PromptFilterSettings.model_validate((settings or {}).get('promptFilters') or {})


class FileSource(BaseModel):
    type: Literal['file', 'filesystem']
    id: str = Field(min_length=1)
    machine_id: str | None = None
    session_id: str | None = None

    @model_validator(mode='after')
    def validate_source(self):
        if self.type == 'filesystem' and not self.machine_id:
            raise ValueError('Machine file requires a machine ID')
        if self.type == 'file' and (self.machine_id is not None or self.session_id is not None):
            raise ValueError('Unexpected machine file fields')
        return self

    @property
    def key(self):
        fields = [self.type, self.id, self.machine_id, self.session_id]
        return hashlib.sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()


def file_source(attachment):
    if not isinstance(attachment, dict):
        return None
    kind = attachment.get('type')
    if kind == 'file' and attachment.get('id'):
        return FileSource(type='file', id=attachment['id'])
    if kind == 'filesystem' and (attachment.get('machine_id') or attachment.get('terminal_id')):
        return FileSource(
            type='filesystem',
            id=attachment.get('path') or attachment.get('id'),
            machine_id=attachment.get('machine_id') or attachment.get('terminal_id'),
            session_id=attachment.get('session_id'),
        )
    return None


def is_text_attachment(name, content_type=None):
    return (content_type or '').lower().startswith('text/') or Path(name or '').suffix.lower() in TEXT_EXTENSIONS


def normalize_text(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = data.decode('utf-16')
    else:
        text = data.decode('utf-8-sig')
    if '\x00' in text:
        raise ValueError('Attachment contains binary data')
    return text.encode('utf-8')


def apply_delta(content, edits, replacements):
    """Apply UTF-8 byte ranges; an invalid entry invalidates the entire delta."""
    if not isinstance(edits, list):
        raise ValueError('Invalid edits')
    chunks = []
    offset = 0
    for edit in edits:
        if not isinstance(edit, (list, tuple)) or len(edit) != 3:
            raise ValueError('Invalid edit')
        start, end, rule = edit
        if type(start) is not int or type(end) is not int or not isinstance(rule, str):
            raise ValueError('Invalid range')
        if start < offset or start >= end or end > len(content) or rule not in replacements:
            raise ValueError('Invalid range')
        if any(index < len(content) and content[index] & 0xC0 == 0x80 for index in (start, end)):
            raise ValueError('Range splits a UTF-8 character')
        chunks.extend((content[offset:start], replacements[rule].encode('utf-8', errors='replace')))
        offset = end
    chunks.append(content[offset:])
    return b''.join(chunks)


@dataclass
class FileSnapshot:
    name: str
    content: bytes

    @cached_property
    def digest(self):
        return hashlib.sha256(self.content).hexdigest()


async def read_file_snapshot(request, user, source):
    from open_webui.models.config import Config

    # The configured upload limit also applies when reading existing attachments.
    max_size = await Config.get('rag.file.max_size')
    max_bytes = int(max_size or 100) * 1024 * 1024
    try:
        if source.type == 'filesystem':
            from open_webui.models.chats import Chats
            from open_webui.utils.chat import get_temporary_chat
            from open_webui.utils.chat_id import is_saved_chat_id, is_temporary_chat_id
            from open_webui.utils.machines import get_machine_file

            name = Path(source.id).name
            mime = mimetypes.guess_type(name)[0]
            known_text = is_text_attachment(name, mime)
            if mime not in (None, 'application/octet-stream') and not known_text:
                return None
            chat_id = source.session_id
            if chat_id and is_saved_chat_id(chat_id):
                if not await Chats.get_accessible_chat_by_id(chat_id, user, permission='read'):
                    raise HTTPException(404, 'File is unavailable')
            elif chat_id and is_temporary_chat_id(chat_id):
                owner = await get_temporary_chat(getattr(request.app.state, 'redis', None), chat_id)
                if not owner or owner['user_id'] != user.id:
                    raise HTTPException(404, 'File is unavailable')
            data = await get_machine_file(
                request, user, {'machine_id': source.machine_id, 'chat_id': chat_id}, source.id, max_bytes=max_bytes
            )
        else:
            from open_webui.models.files import Files
            from open_webui.storage.provider import Storage
            from open_webui.utils.access_control.files import has_access_to_file

            file = await Files.get_file_by_id(source.id)
            if not file or (
                file.user_id != user.id and user.role != 'admin'
                and not await has_access_to_file(source.id, 'read', user)
            ):
                raise HTTPException(404, 'File is unavailable')

            name = file.filename
            mime = ((file.meta or {}).get('content_type') or '').lower().split(';', 1)[0]
            if mime in ('', 'application/octet-stream'):
                mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
            known_text = is_text_attachment(name, mime)
            if mime != 'application/octet-stream' and not known_text:
                return None
            if not file.path:
                text = (file.data or {}).get('content')
                if not isinstance(text, str) or len(text.encode('utf-8')) > max_bytes:
                    raise HTTPException(422, 'Text attachment is unavailable')
                return FileSnapshot(name, text.encode('utf-8'))

            def read():
                path = Path(Storage.get_file(file.path))
                with path.open('rb') as handle:
                    return handle.read(max_bytes + 1)

            data = await asyncio.to_thread(read)
        if len(data) > max_bytes:
            raise HTTPException(413, 'Text attachment exceeds the file size limit')
        try:
            return FileSnapshot(name, normalize_text(data))
        except ValueError:
            if not known_text:
                return None
            raise
    except (OSError, ValueError) as error:
        raise HTTPException(422, 'Could not read the text attachment') from error


def stale_delta(source=None):
    return HTTPException(409, {
        'code': 'prompt_filter_delta_stale',
        'message': 'Open the chat in the browser to check this attachment again.',
        **({'source': source.model_dump(exclude_none=True)} if source else {}),
    })


async def prepare_file_copies(request, user, filters, attachments):
    from open_webui.models.prompt_filter_deltas import read_delta

    copies = {}
    for attachment in attachments:
        source = file_source(attachment)
        if not source or source.key in copies:
            continue
        snapshot = await read_file_snapshot(request, user, source)
        if snapshot is None:
            continue
        edits = await read_delta(user.id, source.key, snapshot.digest, filters.revision)
        if edits is None:
            raise stale_delta(source)
        try:
            content = apply_delta(snapshot.content, edits, filters.replacements)
        except ValueError as error:
            raise stale_delta(source) from error
        copies[source.key] = {'name': snapshot.name, 'content': content, 'source': source}
    return copies


def exclude_originals(attachments, copies):
    return [
        file for file in attachments
        if not (source := file_source(file)) or source.key not in copies
    ]


def inject_file_copies(messages, copies):
    if not copies:
        return messages
    index = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get('role') == 'user'), None)
    if index is None:
        return messages
    content = messages[index].get('content') or ''
    sections = []
    for file in copies.values():
        name = file['name'].replace('\n', ' ').replace('\r', ' ')
        sections.append(f'File: {name}\n{file["content"].decode("utf-8")}')
    context = '\n\n' + '\n\n'.join(sections)
    result = list(messages)
    result[index] = {
        **messages[index],
        'content': [*content, {'type': 'text', 'text': context}] if isinstance(content, list) else content + context,
    }
    return result
