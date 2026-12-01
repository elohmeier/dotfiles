<script lang="ts">
	import CircleAlertIcon from '@lucide/svelte/icons/circle-alert';
	import CircleCheckIcon from '@lucide/svelte/icons/circle-check';
	import ImageIcon from '@lucide/svelte/icons/image';
	import ScrollTextIcon from '@lucide/svelte/icons/scroll-text';
	import WrenchIcon from '@lucide/svelte/icons/wrench';
	import { onMount } from 'svelte';
	import SearchText from '#lib/components/search-text.svelte';
	import * as Bubble from '#lib/components/ui/bubble/index.js';
	import * as CodeBlock from '#lib/components/ui/code-block/index.js';
	import * as Marker from '#lib/components/ui/marker/index.js';
	import * as Message from '#lib/components/ui/message/index.js';
	import * as MessageScroller from '#lib/components/ui/message-scroller/index.js';
	import * as Trace from '#lib/components/ui/trace/index.js';
	import type { Block, Item } from '#lib/api.js';
	import { renderMarkdown } from '#lib/markdown.js';

	let {
		messages,
		focus,
		pattern
	}: { messages: Item[]; focus: string | null; pattern: RegExp | null } = $props();
	let root = $state<HTMLDivElement | null>(null);

	type Tool = Extract<Block, { type: 'tool' }>;
	type Segment = { tools: Tool[] } | { block: Exclude<Block, Tool> };

	function segments(blocks: Block[]) {
		const result: Segment[] = [];
		for (const block of blocks) {
			const last = result.at(-1);
			if (block.type !== 'tool') result.push({ block });
			else if (last && 'tools' in last) last.tools.push(block);
			else result.push({ tools: [block] });
		}
		return result;
	}

	function summary(tool: Tool) {
		try {
			const input = JSON.parse(tool.input);
			const value = [
				'command',
				'CommandLine',
				'cmd',
				'file_path',
				'path',
				'Path',
				'pattern',
				'query',
				'url',
				'description',
				'toolSummary'
			]
				.map((key) => input?.[key])
				.find((value) => value);
			return String(Array.isArray(value) ? value.join(' ') : (value ?? '')).split('\n')[0];
		} catch {
			return tool.input.split('\n')[0];
		}
	}

	function counts(tools: Tool[]) {
		const names = new Map<string, number>();
		for (const tool of tools) names.set(tool.name, (names.get(tool.name) ?? 0) + 1);
		return [...names].map(([name, count]) => (count > 1 ? `${name} ×${count}` : name)).join(' · ');
	}

	const matchesTool = (tool: Tool) => pattern?.test(tool.name) || pattern?.test(tool.input);

	const time = (timestamp: string) =>
		timestamp ? new Date(timestamp).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '';

	const scroller = MessageScroller.useMessageScroller();
	onMount(() => {
		if (!focus) return;
		scroller.scrollToMessage(focus);
		const frame = requestAnimationFrame(() => {
			root
				?.querySelector(`[data-message-id="${focus}"] mark.search-highlight`)
				?.scrollIntoView({ block: 'center', inline: 'nearest' });
		});
		return () => cancelAnimationFrame(frame);
	});
</script>

{#snippet markdown(text: string)}
	<div class="transcript-markdown text-sm leading-relaxed">
		{@html renderMarkdown(text, pattern)}
	</div>
{/snippet}

{#snippet toolCode(text: string, error = false)}
	<CodeBlock.Root size="sm" variant={error ? 'destructive' : 'default'}>
		<CodeBlock.Content wrap class="max-h-64">
			<span class="min-w-0"><SearchText {text} {pattern} /></span>
		</CodeBlock.Content>
	</CodeBlock.Root>
{/snippet}

{#snippet tool(tool: Tool, focused: boolean)}
	<Trace.Collapsible open={focused && !!matchesTool(tool)}>
		<Trace.CollapsibleTrigger>
			<Trace.Line status={tool.error ? 'error' : undefined}>
				<Trace.Icon>
					{#if tool.error}<CircleAlertIcon />{:else}<CircleCheckIcon />{/if}
				</Trace.Icon>
				<Trace.Title class="truncate">
					<span class="font-medium"><SearchText text={tool.name} {pattern} /></span>
					<span class="font-mono text-xs"><SearchText text={summary(tool)} {pattern} /></span>
				</Trace.Title>
			</Trace.Line>
		</Trace.CollapsibleTrigger>
		<Trace.CollapsibleContent class="flex flex-col gap-2">
			{#if tool.input}
				{@render toolCode(tool.input)}
			{/if}
			{#if tool.output}
				{@render toolCode(tool.output, tool.error)}
			{/if}
		</Trace.CollapsibleContent>
	</Trace.Collapsible>
{/snippet}

<MessageScroller.Root bind:ref={root} class="flex-1">
	<MessageScroller.Viewport>
		<MessageScroller.Content class="mx-auto w-full max-w-3xl gap-6 px-6 py-8">
			{#each messages as item (item.id)}
				<MessageScroller.Item messageId={item.id} scrollAnchor={item.role === 'user'}>
					{#if item.role === 'user'}
						<Message.Root align="end">
							<Message.Content>
								{#each item.blocks as block, index (index)}
									{#if block.type === 'summary'}
										<Trace.Collapsible open={item.id === focus && !!pattern?.test(block.text)}>
											<Trace.CollapsibleTrigger>
												<Trace.Line>
													<Trace.Icon><ScrollTextIcon /></Trace.Icon>
													<Trace.Title>Context summary</Trace.Title>
												</Trace.Line>
											</Trace.CollapsibleTrigger>
											<Trace.CollapsibleContent>
												{@render markdown(block.text)}
											</Trace.CollapsibleContent>
										</Trace.Collapsible>
									{:else if block.type === 'text'}
										<Bubble.Root>
											<Bubble.Content>{@render markdown(block.text)}</Bubble.Content>
										</Bubble.Root>
									{:else if block.type === 'image'}
										<Marker.Root>
											<Marker.Icon><ImageIcon /></Marker.Icon>
											<Marker.Content>Image</Marker.Content>
										</Marker.Root>
									{/if}
								{/each}
								<Message.Footer>{time(item.timestamp)}</Message.Footer>
							</Message.Content>
						</Message.Root>
					{:else}
						<Message.Root>
							<Message.Content class="w-full gap-3">
								{#each segments(item.blocks) as segment, index (index)}
									{#if 'tools' in segment}
										{#if segment.tools.length === 1}
											<Trace.Root>{@render tool(segment.tools[0], item.id === focus)}</Trace.Root>
										{:else}
											<Trace.Collapsible open={item.id === focus && segment.tools.some(matchesTool)}>
												<Trace.CollapsibleTrigger>
													<Trace.Line
														status={segment.tools.some((tool) => tool.error) ? 'error' : undefined}
													>
														<Trace.Icon><WrenchIcon /></Trace.Icon>
														<Trace.Title class="truncate">
															<SearchText text={counts(segment.tools)} {pattern} />
														</Trace.Title>
													</Trace.Line>
												</Trace.CollapsibleTrigger>
												<Trace.CollapsibleContent>
													<Trace.Root>
														{#each segment.tools as entry, index (index)}
															{@render tool(entry, item.id === focus)}
														{/each}
													</Trace.Root>
												</Trace.CollapsibleContent>
											</Trace.Collapsible>
										{/if}
									{:else if segment.block.type === 'image'}
										<Marker.Root>
											<Marker.Icon><ImageIcon /></Marker.Icon>
											<Marker.Content>Image</Marker.Content>
										</Marker.Root>
									{:else}
										{@render markdown(segment.block.text)}
									{/if}
								{/each}
								<Message.Footer>{time(item.timestamp)}</Message.Footer>
							</Message.Content>
						</Message.Root>
					{/if}
				</MessageScroller.Item>
			{/each}
		</MessageScroller.Content>
	</MessageScroller.Viewport>
	<MessageScroller.Button />
</MessageScroller.Root>
