import { sha256 } from 'js-sha256';
import { WEBUI_API_BASE_URL } from '$lib/constants';
import { machineIdOf } from '$lib/utils/machines';
import { applyMatches, FILTER_VERSION, type FileDeltaEdit, type PromptFilters } from './matcher';
import type { PromptFilterWorker } from './worker';

export type FileSource =
	| { type: 'file'; id: string }
	| { type: 'filesystem'; id: string; machine_id: string; session_id?: string | null };

type Attachment = {
	type?: string;
	id?: string;
	path?: string;
	name?: string;
	content_type?: string;
	content?: string;
	session_id?: string | null;
	file?: { data?: { content?: string } };
};

type Snapshot =
	| { eligible: false }
	| { eligible: true; count: number; revision: string }
	| { eligible: true; text: string; digest: string; revision: string };

const textExtensions = new Set([
	'txt',
	'md',
	'csv',
	'json',
	'js',
	'ts',
	'css',
	'html',
	'xml',
	'yaml',
	'yml',
	'rtf'
]);

export function isPlainTextFile(name = '', contentType = '') {
	return (
		contentType.toLowerCase().startsWith('text/') ||
		textExtensions.has(name.split('.').at(-1)?.toLowerCase() ?? '')
	);
}

export async function isTextUpload(file: File) {
	if (isPlainTextFile(file.name, file.type)) return true;
	if (file.type && file.type !== 'application/octet-stream') return false;
	const sampleLimit = 64 * 1024;
	try {
		const bytes = new Uint8Array(await file.slice(0, sampleLimit).arrayBuffer());
		const encoding =
			bytes[0] === 0xff && bytes[1] === 0xfe
				? 'utf-16le'
				: bytes[0] === 0xfe && bytes[1] === 0xff
					? 'utf-16be'
					: 'utf-8';
		const text = new TextDecoder(encoding, { fatal: true }).decode(bytes, {
			stream: file.size > sampleLimit
		});
		return !text.includes('\0');
	} catch {
		return false;
	}
}

export function attachmentSource(file: Attachment): FileSource | undefined {
	if (file.type === 'file' && file.id) return { type: 'file', id: file.id };
	const id = file.path ?? file.id;
	const machine_id = machineIdOf(file);
	if (file.type === 'filesystem' && id && machine_id) {
		return { type: 'filesystem', id, machine_id, session_id: file.session_id };
	}
}

export function inlineText(file: Attachment) {
	return file.type === 'text' && isPlainTextFile(file.name, file.content_type)
		? (file.content ?? file.file?.data?.content)
		: undefined;
}

async function request<T>(token: string, path: string, method: string, body: object): Promise<T> {
	const response = await fetch(`${WEBUI_API_BASE_URL}/prompt-filters/files/${path}`, {
		method,
		cache: 'no-store',
		headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
		body: JSON.stringify(body)
	});
	if (response.status === 409) throw new Error('stale');
	if (!response.ok) throw new Error('file');
	return response.json();
}

export function ruleDigest(options: PromptFilters) {
	return sha256(
		JSON.stringify([
			FILTER_VERSION,
			options.defaultReplacement,
			options.rules.map((rule) => [
				rule.id,
				rule.pattern,
				rule.mode,
				rule.caseSensitive,
				rule.replacement ?? null
			])
		])
	);
}

export async function ensureFileDelta(
	token: string,
	source: FileSource,
	options: PromptFilters,
	worker: PromptFilterWorker,
	retry = true
): Promise<number | undefined> {
	const snapshot = await request<Snapshot>(token, 'resolve', 'POST', source);
	if (!snapshot.eligible) return;
	if (snapshot.revision !== ruleDigest(options)) throw new Error('changed');
	if ('count' in snapshot) return snapshot.count;
	const [result] = await worker.scan(options, [{ text: snapshot.text, file: true }]);
	try {
		const saved = await request<{ count: number }>(token, 'delta', 'PUT', {
			source,
			digest: snapshot.digest,
			revision: snapshot.revision,
			edits: (result.edits ?? []) satisfies FileDeltaEdit[]
		});
		return saved.count;
	} catch (error) {
		if (retry && error instanceof Error && error.message === 'stale') {
			return ensureFileDelta(token, source, options, worker, false);
		}
		throw error;
	}
}

export async function checkInlineText(
	file: Attachment,
	options: PromptFilters,
	worker: PromptFilterWorker
) {
	const original = inlineText(file);
	if (original === undefined) return;
	const [result] = await worker.scan(options, [{ text: original }]);
	const matches = (result.matches ?? []).filter(
		({ start, end, replacement }) => original.slice(start, end) !== replacement
	);
	return {
		name: file.name ?? 'attachment.txt',
		content: applyMatches(original, matches).text,
		count: matches.length
	};
}

export async function prepareAttachmentChecks(
	token: string,
	files: Attachment[],
	options: PromptFilters,
	worker: PromptFilterWorker
) {
	const seen = new Set<string>();
	const inline: { name: string; content: string }[] = [];
	for (const file of files) {
		const source = attachmentSource(file);
		const key = source ? JSON.stringify(source) : file.id;
		if (key && seen.has(key)) continue;
		if (key) seen.add(key);
		if (source) await ensureFileDelta(token, source, options, worker);
		else {
			const checked = await checkInlineText(file, options, worker);
			if (checked) inline.push({ name: checked.name, content: checked.content });
		}
	}
	return inline;
}
