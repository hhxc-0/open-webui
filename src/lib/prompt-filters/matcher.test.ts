import { Schema, type Node } from '@tiptap/pm/model';
import { EditorState, TextSelection } from '@tiptap/pm/state';
import type { Editor } from '@tiptap/core';
import { describe, expect, it, vi } from 'vitest';
import { checkDraft } from './draft';
import { editorText, EditorFilterRanges } from './editor';
import {
	applyMatches,
	compileFilters,
	compileRule,
	fileDelta,
	filterPolicy,
	filterSettings,
	findMatches,
	type FilterMode,
	type PromptFilter
} from './matcher';

const rule = (pattern: string, patch: Partial<PromptFilter> = {}): PromptFilter => ({
	id: 'rule',
	pattern,
	mode: 'plain',
	caseSensitive: true,
	...patch
});
const options = (rules: PromptFilter[]) => filterSettings({ ...filterSettings(), rules });
const replacements = (text: string, rules: PromptFilter[]) =>
	applyMatches(text, findMatches(text, compileFilters(options(rules)))).text;

describe('prompt filters', () => {
	it.each([
		['plain', 'a.b', 'a.b axb a.b', '[redacted] axb [redacted]'],
		['words', 'café', 'café décafé café_café café', '[redacted] décafé café_café [redacted]'],
		['escapes', String.raw`one\ntwo\tthree\r\\`, 'one\ntwo\tthree\r\\', '[redacted]'],
		['regex', 'a[0-9]+', 'a12 a2 ax', '[redacted] [redacted] ax']
	])('checks all %s matches', (mode, pattern, input, output) => {
		expect(replacements(input, [rule(pattern, { mode: mode as FilterMode })])).toBe(output);
	});

	it('supports case sensitivity and an intentionally empty or literal replacement', () => {
		expect(replacements('a A', [rule('a')])).toBe('[redacted] A');
		expect(replacements('a A', [rule('a', { caseSensitive: false, replacement: '' })])).toBe(' ');
		expect(replacements('a', [rule('(a)', { mode: 'regex', replacement: '$1' })])).toBe('$1');
	});

	it('rejects invalid and empty patterns', () => {
		expect(() => compileRule(rule(''))).toThrow('empty');
		expect(() => compileRule(rule('(', { mode: 'regex' }))).toThrow('regex');
		expect(() => compileRule(rule(String.raw`\q`, { mode: 'escapes' }))).toThrow('escape');
		expect(() => compileRule(rule('\\', { mode: 'escapes' }))).toThrow('escape');
	});

	it('ignores zero-length matches and replaces an overlapping union once', () => {
		expect(replacements('😀bb', [rule('(?=😀)|b', { mode: 'regex', replacement: 'x' })])).toBe(
			'😀xx'
		);
		expect(
			replacements('abcdef gh', [
				rule('abc', { replacement: 'A' }),
				rule('abcd', { id: 'second', replacement: 'B' }),
				rule('cdef', { id: 'third', replacement: 'C' })
			])
		).toBe('A gh');
	});

	it('stores file edits as UTF-8 offsets with no original or replacement text', () => {
		const input = '😀 abc abc';
		const matches = findMatches(input, compileFilters(options([rule('abc', { replacement: '' })])));
		expect(fileDelta(input, matches)).toEqual([
			[5, 8, 'rule'],
			[9, 12, 'rule']
		]);
	});

	it('leaves local drafts unchanged and blocks ambiguous external selections', async () => {
		const settings = options([rule('private')]);
		const worker = { scan: vi.fn() };
		expect(filterPolicy(settings, ['local'])).toBe('skip');
		expect(filterPolicy(settings, ['local', 'external'])).toBe('filter');
		expect(filterPolicy(settings, ['unknown', 'external'])).toBe('unknown');
		expect(filterPolicy({ ...settings, scope: 'all' }, ['unknown'])).toBe('filter');
		expect(await checkDraft(worker, settings, 'skip', 'private')).toBeUndefined();
		await expect(checkDraft(worker, settings, 'unknown', 'private')).rejects.toThrow('unknown');
		expect(worker.scan).not.toHaveBeenCalled();
	});

	it('waits for a pending send check and reuses already-filtered text at the same revision', async () => {
		const settings = options([rule('private', { replacement: 'private-filtered' })]);
		let release!: () => void;
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		const worker = {
			scan: vi.fn(async (_settings, [{ text }]) => {
				await pending;
				return [{ matches: findMatches(text, compileFilters(settings)) }];
			})
		};
		const send = vi.fn();
		const submission = checkDraft(worker, settings, 'filter', 'private').then(send);
		await Promise.resolve();
		expect(send).not.toHaveBeenCalled();
		release();
		await submission;
		const checked = send.mock.calls[0][0];
		expect(checked.text).toBe('private-filtered');
		expect(await checkDraft(worker, settings, 'filter', checked.text, checked)).toBe(checked);
		expect(worker.scan).toHaveBeenCalledTimes(1);
	});
});

const schema = new Schema({
	nodes: {
		doc: { content: 'paragraph+' },
		paragraph: { content: 'inline*' },
		hardBreak: { inline: true, group: 'inline' },
		text: { group: 'inline' }
	}
});

function makeEditor(doc: Node) {
	const protectedRanges = new EditorFilterRanges();
	let state = EditorState.create({ doc });
	const editor = {
		get state() {
			return state;
		},
		view: {
			dispatch(transaction: Parameters<typeof state.apply>[0]) {
				state = state.apply(transaction);
				protectedRanges.update(transaction);
			}
		}
	};
	return { editor: editor as unknown as Editor, protectedRanges };
}

it('uses the same matches in preview and a paste crossing an edit boundary, and maps the selection', () => {
	const settings = options([rule('private')]);
	const { editor, protectedRanges } = makeEditor(
		schema.node('doc', {}, [schema.node('paragraph', {}, [schema.text('pri suffix')])])
	);
	editor.view.dispatch(editor.state.tr.insertText('vate', 4).setMeta('paste', true));
	editor.view.dispatch(editor.state.tr.setSelection(TextSelection.create(editor.state.doc, 8, 15)));
	const projection = editorText(editor.state.doc);
	const matches = findMatches(projection.text, compileFilters(settings));
	expect(matches.map(({ start, end }) => projection.text.slice(start, end))).toEqual(['private']);
	const preview = applyMatches(
		'private suffix',
		findMatches('private suffix', compileFilters(settings))
	).text;
	protectedRanges.apply(editor, projection, matches, new Map());
	expect(editorText(editor.state.doc).text).toBe(preview);
	expect(editor.state.selection.from).toBe(11);
	expect(editor.state.selection.to).toBe(18);
});

it('protects generated replacements on later edits but checks matches across inserted text', () => {
	const { editor, protectedRanges } = makeEditor(
		schema.node('doc', {}, [schema.node('paragraph', {}, schema.text('private'))])
	);
	const rules = compileFilters(
		options([rule('private', { replacement: 'private!' }), rule('!x', { id: 'other' })])
	);
	const first = editorText(editor.state.doc);
	protectedRanges.apply(editor, first, findMatches(first.text, rules), new Map());
	editor.view.dispatch(editor.state.tr.insertText('x', 9));
	const last = editorText(editor.state.doc);
	expect(findMatches(last.text, rules, protectedRanges.project(last))).toEqual([
		{ start: 7, end: 9, ruleId: 'other', replacement: '[redacted]' }
	]);
});

it('terminates a stalled worker and starts a fresh one for the next check', async () => {
	vi.useFakeTimers();
	const { PromptFilterWorker } = await import('./worker');
	const terminate = vi.fn();
	const fake = vi.fn();
	vi.stubGlobal(
		'Worker',
		class {
			onmessage: ((event: { data: unknown }) => void) | null = null;
			constructor() {
				fake();
			}
			terminate = terminate;
			postMessage({ id }: { id: number }) {
				if (fake.mock.calls.length > 1) {
					queueMicrotask(() => this.onmessage?.({ data: { id, results: [{ matches: [] }] } }));
				}
			}
		}
	);
	const worker = new PromptFilterWorker();
	try {
		const stalled = expect(
			worker.scan(options([rule('(a+)+$', { mode: 'regex' })]), [{ text: 'a' }])
		).rejects.toThrow('timeout');
		await vi.advanceTimersByTimeAsync(1500);
		await stalled;
		expect(terminate).toHaveBeenCalledTimes(1);
		expect(await worker.scan(options([rule('a')]), [{ text: 'b' }])).toEqual([{ matches: [] }]);
	} finally {
		worker.destroy();
		vi.unstubAllGlobals();
		vi.useRealTimers();
	}
});
