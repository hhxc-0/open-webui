import { compileFilters, fileDelta, findMatches, type PromptFilters, type Range } from './matcher';

let revision = '';
let rules: ReturnType<typeof compileFilters> = [];

self.onmessage = ({
	data
}: MessageEvent<{
	id: number;
	settings: PromptFilters;
	inputs: { text: string; protectedRanges?: Range[]; file?: boolean }[];
}>) => {
	try {
		const nextRevision = JSON.stringify(data.settings);
		if (revision !== nextRevision) {
			rules = compileFilters(data.settings);
			revision = nextRevision;
		}
		const results = data.inputs.map(({ text, protectedRanges, file }) => {
			const matches = findMatches(text, rules, protectedRanges);
			return file ? { edits: fileDelta(text, matches) } : { matches };
		});
		self.postMessage({ id: data.id, results });
	} catch (error) {
		const message = error instanceof Error ? error.message : '';
		self.postMessage({
			id: data.id,
			error: ['empty', 'escape', 'regex'].includes(message) ? message : 'invalid'
		});
	}
};
