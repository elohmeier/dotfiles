import type { SearchHighlights } from '#lib/api.js';

export function searchPattern(highlights?: SearchHighlights) {
	if (!highlights) return null;
	const alternatives = [
		...highlights.literal.map((text) => ({ text, literal: true })),
		...highlights.indexed.map((text) => ({ text, literal: false }))
	]
		.sort((a, b) => b.text.length - a.text.length)
		.map(({ text, literal }) => {
			const word = literal ? '[\\p{L}\\p{N}_]' : '[\\p{L}\\p{N}\\p{Co}]';
			const start = new RegExp(`^${word}`, 'u').test(text) ? `(?<!${word})` : '';
			const end = new RegExp(`${word}$`, 'u').test(text) ? `(?!${word})` : '';
			const escaped = text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
			return start + escaped + end;
		});
	return alternatives.length ? new RegExp(`(${alternatives.join('|')})`, 'iu') : null;
}
