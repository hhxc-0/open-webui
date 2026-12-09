export const FILTER_VERSION = 1;
export const FILTER_DELAY = 75;

export type FilterMode = 'plain' | 'words' | 'escapes' | 'regex';
export type PromptFilter = {
	id: string;
	pattern: string;
	mode: FilterMode;
	caseSensitive: boolean;
	replacement?: string;
};
export type PromptFilters = {
	scope: 'external' | 'all';
	defaultReplacement: string;
	filterTextFiles: boolean;
	rules: PromptFilter[];
};
export type Range = { start: number; end: number };
export type FilterMatch = Range & { ruleId: string; replacement: string };
export type FilterPolicy = 'skip' | 'filter' | 'unknown';
export type Destination = 'local' | 'external' | 'unknown';

export const DEFAULT_PROMPT_FILTERS: PromptFilters = {
	scope: 'external',
	defaultReplacement: '[redacted]',
	filterTextFiles: false,
	rules: []
};
export const FILTER_MODES: FilterMode[] = ['plain', 'words', 'escapes', 'regex'];

export function filterSettings(value?: PromptFilters | null): PromptFilters {
	return { ...DEFAULT_PROMPT_FILTERS, ...value };
}

export function filterPolicy(
	settings: PromptFilters,
	destinations: (Destination | null | undefined)[]
): FilterPolicy {
	if (!settings.rules.length) return 'skip';
	if (settings.scope === 'all') return 'filter';
	if (
		!destinations.length ||
		destinations.some((destination) => !destination || destination === 'unknown')
	) {
		return 'unknown';
	}
	return destinations.includes('external') ? 'filter' : 'skip';
}

const escapes: Record<string, string> = { n: '\n', r: '\r', t: '\t', '\\': '\\' };
const literal = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const wordCharacter = '[\\p{L}\\p{M}\\p{N}\\p{Pc}]';

export function compileRule(rule: PromptFilter): RegExp {
	if (!rule.pattern.length) throw new Error('empty');
	let pattern = rule.pattern;
	if (rule.mode === 'escapes') {
		pattern = pattern.replace(/\\([\s\S]|$)/g, (_, key) => {
			if (!(key in escapes)) throw new Error('escape');
			return escapes[key];
		});
	}
	if (rule.mode !== 'regex') pattern = literal(pattern);
	if (rule.mode === 'words') pattern = `(?<!${wordCharacter})${pattern}(?!${wordCharacter})`;
	try {
		return new RegExp(pattern, rule.caseSensitive ? 'gu' : 'giu');
	} catch {
		throw new Error('regex');
	}
}

export function compileFilters(settings: PromptFilters) {
	return settings.rules.map((rule) => ({
		id: rule.id,
		expression: compileRule(rule),
		replacement: rule.replacement ?? settings.defaultReplacement
	}));
}

/** Each rule matches globally. The winning rule replaces the union of overlapping matches. */
export function findMatches(
	text: string,
	rules: ReturnType<typeof compileFilters>,
	protectedRanges: Range[] = []
): FilterMatch[] {
	const candidates: (FilterMatch & { order: number })[] = [];
	for (const [order, rule] of rules.entries()) {
		let protectedIndex = 0;
		for (const match of text.matchAll(rule.expression)) {
			const start = match.index;
			const end = start + match[0].length;
			if (start === end) continue;
			while (protectedRanges[protectedIndex]?.end <= start) protectedIndex++;
			const protectedRange = protectedRanges[protectedIndex];
			if (protectedRange && protectedRange.start <= start && protectedRange.end >= end) continue;
			candidates.push({ start, end, ruleId: rule.id, replacement: rule.replacement, order });
		}
	}
	candidates.sort((left, right) => left.start - right.start || left.order - right.order);
	const matches: FilterMatch[] = [];
	for (const { start, end, ruleId, replacement } of candidates) {
		const previous = matches.at(-1);
		if (previous && start < previous.end) previous.end = Math.max(previous.end, end);
		else matches.push({ start, end, ruleId, replacement });
	}
	return matches;
}

export function applyMatches(
	text: string,
	matches: FilterMatch[]
): { text: string; ranges: Range[] } {
	const output: string[] = [];
	const ranges: Range[] = [];
	let offset = 0;
	let length = 0;
	for (const match of matches) {
		if (text.slice(match.start, match.end) === match.replacement) continue;
		const unchanged = text.slice(offset, match.start);
		output.push(unchanged, match.replacement);
		length += unchanged.length;
		if (match.replacement.length)
			ranges.push({ start: length, end: length + match.replacement.length });
		length += match.replacement.length;
		offset = match.end;
	}
	output.push(text.slice(offset));
	return { text: output.join(''), ranges };
}

export type FileDeltaEdit = [start: number, end: number, ruleId: string];

export function fileDelta(text: string, matches: FilterMatch[]): FileDeltaEdit[] {
	const encoder = new TextEncoder();
	let cursor = 0;
	let bytes = 0;
	const edits: FileDeltaEdit[] = [];
	for (const match of matches) {
		const original = text.slice(match.start, match.end);
		if (original === match.replacement) continue;
		const start = bytes + encoder.encode(text.slice(cursor, match.start)).length;
		bytes = start + encoder.encode(original).length;
		cursor = match.end;
		edits.push([start, bytes, match.ruleId]);
	}
	return edits;
}
