import MarkdownIt from 'markdown-it';

const markdown = new MarkdownIt({ html: false, breaks: true, linkify: true });

markdown.renderer.rules.table_open = () => '<div class="markdown-table"><table>\n';
markdown.renderer.rules.table_close = () => '</table></div>\n';
markdown.renderer.rules.image = (tokens, index, options, env, renderer) => {
	const alt = renderer.renderInlineAsText(tokens[index].children ?? [], options, env);
	return markdown.utils.escapeHtml(alt || 'Image');
};

const link = markdown.renderer.rules.link_open;
markdown.renderer.rules.link_open = (tokens, index, options, env, renderer) => {
	if (/^https?:\/\//i.test(String(tokens[index].attrGet('href') ?? ''))) {
		tokens[index].attrSet('target', '_blank');
		tokens[index].attrSet('rel', 'noopener noreferrer');
	}
	return link?.(tokens, index, options, env, renderer) ?? renderer.renderToken(tokens, index, options);
};

export function renderMarkdown(text: string, pattern: RegExp | null) {
	const html = markdown.render(text);
	if (!pattern) return html;

	const template = document.createElement('template');
	template.innerHTML = html;
	const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
	const nodes: Text[] = [];
	for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node as Text);
	for (const node of nodes) {
		const parts = node.data.split(pattern);
		if (parts.length === 1) continue;
		const highlighted = document.createDocumentFragment();
		for (const [index, part] of parts.entries()) {
			if (index % 2 === 0) {
				highlighted.append(part);
			} else {
				const mark = document.createElement('mark');
				mark.className = 'search-highlight';
				mark.textContent = part;
				highlighted.append(mark);
			}
		}
		node.replaceWith(highlighted);
	}
	return template.innerHTML;
}
