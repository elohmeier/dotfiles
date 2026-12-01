<script lang="ts">
	let { text, pattern }: { text: string; pattern: RegExp | null } = $props();
</script>

{#each pattern ? text.split(pattern) : [text] as part, index (index)}
	{#if index % 2}<mark class="search-highlight">{part}</mark>{:else}{part}{/if}
{/each}
