<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { socket } from '$lib/stores';
	import { getKeyPoolStatus, type KeyPoolStatus } from '$lib/apis/openai/keyPools';

	const i18n = getContext<any>('i18n');

	export let chatId = '';
	export let modelIds: string[] = [];
	export let active = true;

	let statuses: KeyPoolStatus[] = [];
	let sequence = 0;
	let timeout: ReturnType<typeof setTimeout> | undefined;
	let connected: typeof $socket;

	$: modelKey = JSON.stringify([...new Set(modelIds.filter(Boolean))]);
	$: if (active) load(chatId, modelKey, true);
	$: if (!active) clearTimeout(timeout);

	const load = async (id: string, key: string, clear = false) => {
		if (typeof localStorage === 'undefined') return;
		clearTimeout(timeout);
		const request = ++sequence;
		if (clear) statuses = [];
		const ids: string[] = JSON.parse(key);
		if (!ids.length) return;
		const result = await getKeyPoolStatus(localStorage.token, id, ids).catch(() => null);
		if (request !== sequence || !active || id !== chatId || key !== modelKey || !result) return;
		statuses = result;
		const expiry = Math.min(...result.flatMap(({ paused_until }) => paused_until ?? []));
		if (Number.isFinite(expiry)) {
			timeout = setTimeout(() => load(id, key), Math.max(1000, expiry * 1000 - Date.now()));
		}
	};

	const update = () => {
		if (active) load(chatId, modelKey);
	};
	const eventHandler = (event: { chat_id: string; data?: { type?: string } }) => {
		if (event.chat_id === chatId && event.data?.type === 'chat:api_key_pool:updated') update();
	};

	onMount(() => {
		const unsubscribe = socket.subscribe((connection) => {
			connected?.off('events', eventHandler);
			connected?.off('connect', update);
			connected = connection;
			connected?.on('events', eventHandler);
			connected?.on('connect', update);
		});
		return () => {
			unsubscribe();
			connected?.off('events', eventHandler);
			connected?.off('connect', update);
			clearTimeout(timeout);
			sequence++;
		};
	});
</script>

{#each statuses as status}
	<div class="mt-1.5 space-y-1 border-t border-base-100 pt-1.5 dark:border-base-800">
		<div class="font-medium text-base-700 dark:text-base-300">
			{#if status.assignment === 'shared'}
				{$i18n.t('Shared key #{{position}}', { position: status.position })}
			{:else if status.assignment === 'protected'}
				{$i18n.t('Protected key')}
			{:else}
				{$i18n.t('Key assigned on first send')}
			{/if}
		</div>
		{#if status.assignment === 'shared'}
			{@render meter($i18n.t('High group'), status.high_used, status.high_limit)}
			{@render meter($i18n.t('Low group'), status.low_used, status.low_limit)}
			{#if status.stale}<div class="text-base-500">{$i18n.t('Usage is stale')}</div>{/if}
		{/if}
		{#if status.paused_until}
			<div class="text-base-500">
				{$i18n.t('Usage refresh paused until {{time}}', {
					time: new Date(status.paused_until * 1000).toLocaleString($i18n.language, {
						dateStyle: 'short',
						timeStyle: 'short'
					})
				})}
			</div>
		{/if}
	</div>
{/each}

{#snippet meter(label: string, used: number | null, limit: number)}
	<div>
		<div class="flex justify-between gap-1">
			<span>{label}</span>
			<span class="tabular-nums text-base-500">
				{used === null ? $i18n.t('Unavailable') : used.toLocaleString($i18n.language)} / {limit.toLocaleString(
					$i18n.language
				)}
			</span>
		</div>
		<div
			class="mt-0.5 h-1 overflow-hidden rounded-full bg-base-100 dark:bg-base-0/10"
			role="progressbar"
			aria-label={label}
			aria-valuemin={0}
			aria-valuemax={limit}
			aria-valuenow={used === null ? undefined : Math.min(used, limit)}
			aria-valuetext={used === null ? $i18n.t('Unavailable') : `${used} / ${limit}`}
		>
			<div
				class="h-full rounded-full bg-base-400 dark:bg-base-500"
				style:width={`${Math.min(100, ((used ?? 0) / limit) * 100)}%`}
			></div>
		</div>
	</div>
{/snippet}
