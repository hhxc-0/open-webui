import type { Editor } from '@tiptap/core';
import type { Node } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';
import { diffChars } from 'diff';
import { type FilterMatch, type Range } from './matcher';

export function editorText(doc: Node) {
	const parts: string[] = [];
	const starts: number[] = [];
	const ends: number[] = [];
	const links = new Map<string, Range[]>();
	let blockEnd: number | undefined;

	function append(text: string, start: number, end?: number) {
		parts.push(text);
		for (let i = 0; i < text.length; i++) {
			starts.push(start + i);
			ends.push(end ?? start + i + 1);
		}
	}

	doc.descendants((node, pos) => {
		if (node.isTextblock) {
			if (blockEnd !== undefined) append('\n', blockEnd, pos + 1);
			blockEnd = pos + node.nodeSize - 1;
		} else if (node.isText) {
			append(node.text ?? '', pos);
			const href = node.marks.find((mark) => mark.type.name === 'link')?.attrs.href;
			if (typeof href === 'string') {
				const ranges = links.get(href) ?? [];
				ranges.push({ start: pos, end: pos + node.nodeSize });
				links.set(href, ranges);
			}
		} else if (node.type.name === 'hardBreak') {
			append('\n', pos);
		} else if (node.isInline && node.isAtom) {
			append('\uFFFC', pos);
		}
	});
	return { text: parts.join(''), starts, ends, links };
}

export function mapTextRanges(before: string, after: string, ranges: Range[]): Range[] {
	if (before === after || !ranges.length) return ranges;
	const changes = diffChars(before, after, { maxEditLength: 4096, timeout: 20 });
	if (!changes) return [];
	const result: Range[] = [];
	let from = 0;
	let to = 0;
	let index = 0;
	for (const change of changes) {
		const length = change.value.length;
		if (!change.added && !change.removed) {
			while (ranges[index] && ranges[index].start < from + length) {
				const range = ranges[index];
				const start = Math.max(range.start, from);
				const end = Math.min(range.end, from + length);
				if (start < end) result.push({ start: to + start - from, end: to + end - from });
				if (range.end > from + length) break;
				index++;
			}
		}
		if (!change.added) from += length;
		if (!change.removed) to += length;
	}
	return result;
}

export function mergeRanges(ranges: Range[]): Range[] {
	const result: Range[] = [];
	for (const range of [...ranges].sort((a, b) => a.start - b.start)) {
		const last = result.at(-1);
		if (last && last.end >= range.start) last.end = Math.max(last.end, range.end);
		else result.push({ ...range });
	}
	return result;
}

export class EditorFilterRanges {
	private ranges: Range[] = [];
	private revision = '';

	reset(revision: string) {
		if (this.revision === revision) return;
		this.revision = revision;
		this.ranges = [];
	}

	update(transaction: Transaction) {
		if (!transaction.docChanged) return;
		for (const map of transaction.mapping.maps) {
			const next: Range[] = [];
			for (const range of this.ranges) {
				let start = range.start;
				map.forEach((from, to) => {
					if (from >= range.end || to <= start) return;
					if (start < from) next.push({ start: map.map(start, 1), end: map.map(from, -1) });
					start = Math.max(start, to);
				});
				if (start < range.end) next.push({ start: map.map(start, 1), end: map.map(range.end, -1) });
			}
			this.ranges = next.filter(({ start, end }) => start < end);
		}
	}

	project(projection: ReturnType<typeof editorText>): Range[] {
		const ranges: Range[] = [];
		let index = 0;
		for (let offset = 0; offset < projection.text.length; offset++) {
			const start = projection.starts[offset];
			const end = projection.ends[offset];
			while (this.ranges[index]?.end <= start) index++;
			const range = this.ranges[index];
			if (range && range.start <= start && range.end >= end) {
				const last = ranges.at(-1);
				if (last?.end === offset) last.end++;
				else ranges.push({ start: offset, end: offset + 1 });
			}
		}
		return ranges;
	}

	apply(
		editor: Editor,
		projection: ReturnType<typeof editorText>,
		matches: FilterMatch[],
		links: Map<string, string>
	) {
		const { state, view } = editor;
		const tr = state.tr;
		const generated: (Range & { step: number })[] = [];
		for (const [href, replacement] of links) {
			if (href === replacement || !state.schema.marks.link) continue;
			for (const range of projection.links.get(href) ?? []) {
				const marks = state.doc.resolve(range.start).nodeAfter?.marks ?? [];
				const link = marks.find((mark) => mark.type === state.schema.marks.link);
				tr.removeMark(range.start, range.end, state.schema.marks.link);
				if (link && replacement) {
					tr.addMark(
						range.start,
						range.end,
						link.type.create({ ...link.attrs, href: replacement })
					);
				}
			}
		}
		for (const match of [...matches].reverse()) {
			if (projection.text.slice(match.start, match.end) === match.replacement) continue;
			const from = projection.starts[match.start];
			const to = projection.ends[match.end - 1];
			const marks = tr.doc.resolve(from).marksAcross(tr.doc.resolve(to)) ?? [];
			const safeMarks = marks.filter((mark) => mark.type.name !== 'link');
			const inCode = tr.doc.resolve(from).parent.type.spec.code;
			const nodes = (inCode ? [match.replacement] : match.replacement.split('\n')).flatMap(
				(line, i) => [
					...(i ? [state.schema.nodes.hardBreak.create()] : []),
					...(line ? [state.schema.text(line, safeMarks)] : [])
				]
			);
			tr.replaceWith(from, to, nodes);
			if (nodes.length) {
				generated.push({
					start: from,
					end: from + nodes.reduce((sum, node) => sum + node.nodeSize, 0),
					step: tr.mapping.maps.length
				});
			}
		}
		if (!tr.docChanged) return;
		const added = generated.map(({ start, end, step }) => ({
			start: tr.mapping.slice(step).map(start, 1),
			end: tr.mapping.slice(step).map(end, -1)
		}));
		view.dispatch(tr.setMeta('promptFilter', true));
		this.ranges = mergeRanges([...this.ranges, ...added]);
	}
}
