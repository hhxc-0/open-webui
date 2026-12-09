import unittest

from open_webui.utils.prompt_filter_files import (
    FileSource,
    PromptFilterSettings,
    apply_delta,
    exclude_originals,
    inject_file_copies,
    normalize_text,
)
from open_webui.utils.prompt_filter_scope import model_destination, prompt_filter_policy


class PromptFilterScopeTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            'ollama.base_urls': ['https://external.test', 'http://local.test'],
            'ollama.api_configs': {'0': {'connection_type': 'external'}},
            'openai.api_base_urls': ['http://local.test', 'https://external.test'],
            'openai.api_configs': {'http://local.test': {'connection_type': 'local'}},
        }
        self.models = {
            'arbitrary-a': {'id': 'arbitrary-a', 'owned_by': 'openai', 'urlIdx': 0},
            'arbitrary-b': {'id': 'arbitrary-b', 'owned_by': 'openai', 'urlIdx': 1},
            'arbitrary-c': {'id': 'arbitrary-c', 'owned_by': 'ollama', 'ollama': {'urls': [0, 1]}},
            'preset': {'id': 'preset', 'info': {'base_model_id': 'arbitrary-a'}},
            'router': {'id': 'router', 'owned_by': 'router'},
        }

    def destination(self, model_id):
        return model_destination(self.models[model_id], self.models, self.config)

    def test_config_defaults_aliases_and_shared_ollama_destinations(self):
        self.assertEqual(self.destination('arbitrary-a'), 'local')
        self.assertEqual(self.destination('arbitrary-b'), 'external')
        self.assertEqual(self.destination('preset'), 'local')
        self.assertEqual(self.destination('arbitrary-c'), 'unknown')

    def test_router_checks_all_destinations_and_decisions(self):
        routes = [{'model_id': 'preset'}]
        self.config['router.models'] = [{'id': 'router', 'meta': {'routes': routes}}]
        self.assertEqual(self.destination('router'), 'local')
        routes.append({'model_id': 'arbitrary-b'})
        self.assertEqual(self.destination('router'), 'unknown')
        routes[0]['condition'] = 'condition'
        routes.pop()
        self.assertEqual(self.destination('router'), 'unknown')

    def test_mixed_comparisons_and_all_scope(self):
        options = {'scope': 'external', 'rules': [{'id': 'one'}]}
        self.assertEqual(prompt_filter_policy(options, ['local']), 'skip')
        self.assertEqual(prompt_filter_policy(options, ['local', 'external']), 'filter')
        self.assertEqual(prompt_filter_policy(options, ['external', 'unknown']), 'unknown')
        self.assertEqual(prompt_filter_policy({**options, 'scope': 'all'}, ['unknown']), 'filter')


class PromptFilterDeltaTest(unittest.TestCase):
    def test_byte_spans_and_empty_override(self):
        data = normalize_text('😀 secret secret'.encode('utf-16'))
        self.assertEqual(apply_delta(data, [[5, 11, 'a'], [12, 18, 'a']], {'a': ''}), '😀  '.encode())

    def test_invalid_edits(self):
        data = '😀 secret'.encode()
        for edits in ([[1, 4, 'a']], [[5, 11, 'unknown']], [[5, 99, 'a']], [[5, 9, 'a'], [8, 11, 'a']]):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                apply_delta(data, edits, {'a': 'redacted'})

    def test_revision_changes_with_rules_and_default(self):
        base = PromptFilterSettings()
        self.assertNotEqual(base.revision, base.model_copy(update={'defaultReplacement': ''}).revision)
        self.assertEqual(
            base.revision,
            base.model_copy(update={'scope': 'all', 'filterTextFiles': True}).revision,
        )

    def test_request_projection_leaves_original_references_and_messages_intact(self):
        source = FileSource(type='file', id='id')
        files = [{'type': 'file', 'id': 'id'}, {'type': 'file', 'id': 'other'}]
        copies = {source.key: {'name': 'a.txt', 'content': b'Filtered.', 'source': source}}
        self.assertEqual(exclude_originals(files, copies), files[1:])
        messages = [{'role': 'user', 'content': 'Read my file.'}]
        payload = inject_file_copies(messages, copies)
        self.assertEqual(messages[0]['content'], 'Read my file.')
        self.assertEqual(payload[0]['content'], 'Read my file.\n\nFile: a.txt\nFiltered.')


class PromptFilterDeltaStoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_delta_is_bound_to_account_contents_and_rules(self):
        from contextlib import asynccontextmanager
        from unittest.mock import patch

        from open_webui.models.prompt_filter_deltas import PromptFilterDelta, read_delta, write_delta
        from open_webui.models.users import User  # Registers the foreign key in the model metadata.
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        try:
            async with engine.begin() as connection:
                await connection.run_sync(PromptFilterDelta.__table__.create)

            session = async_sessionmaker(engine)

            @asynccontextmanager
            async def db():
                async with session() as connection:
                    yield connection

            edits = [[0, 3, 'rule']]
            with patch('open_webui.models.prompt_filter_deltas.get_async_db_context', db):
                await write_delta('alice', 'file', 'source-version', 'rules-version', edits)
                self.assertEqual(await read_delta('alice', 'file', 'source-version', 'rules-version'), edits)
                self.assertIsNone(await read_delta('bob', 'file', 'source-version', 'rules-version'))
                self.assertIsNone(await read_delta('alice', 'file', 'modified-source', 'rules-version'))
                self.assertIsNone(await read_delta('alice', 'file', 'source-version', 'modified-rules'))
                await write_delta('alice', 'file', 'source-version', 'modified-rules', [])
                self.assertEqual(await read_delta('alice', 'file', 'source-version', 'modified-rules'), [])
        finally:
            await engine.dispose()
