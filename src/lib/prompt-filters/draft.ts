import { applyMatches, type FilterPolicy, type PromptFilters, type Range } from './matcher';
import { mapTextRanges, mergeRanges } from './editor';
import type { PromptFilterWorker } from './worker';

export type DraftReceipt = { text: string; revision: string; ranges: Range[] };
export const filterRevision = (settings: PromptFilters) =>
	JSON.stringify([settings.defaultReplacement, settings.rules]);

const localCommand = /^\/(?:compact|status|comments|fork)(?:\s*)$|^\/(?:side|btw|model)(?:\s|$)/i;

export function isLocalPromptCommand(text: string) {
	return localCommand.test(text.trim());
}

export async function checkDraft(
	worker: Pick<PromptFilterWorker, 'scan'>,
	settings: PromptFilters,
	policy: FilterPolicy,
	text: string,
	previous?: DraftReceipt,
	rescan = false
): Promise<DraftReceipt | undefined> {
	if (policy === 'skip' || !text) return undefined;
	if (policy === 'unknown') throw new Error('unknown');
	const revision = filterRevision(settings);
	if (!rescan && previous?.revision === revision && previous.text === text) return previous;
	const protectedRanges =
		previous?.revision === revision ? mapTextRanges(previous.text, text, previous.ranges) : [];
	const [result] = await worker.scan(settings, [{ text, protectedRanges }]);
	const output = applyMatches(text, result.matches ?? []);
	return {
		text: output.text,
		revision,
		ranges: mergeRanges([...output.ranges, ...mapTextRanges(text, output.text, protectedRanges)])
	};
}
