<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import { v4 as uuidv4 } from 'uuid';
	import Modal from '$lib/components/common/Modal.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import UserSettingField from '../UserSettingField.svelte';
	import UserSettingRow from '../UserSettingRow.svelte';
	import {
		filterSettings,
		FILTER_MODES,
		type FilterMode,
		type PromptFilter
	} from '$lib/prompt-filters/matcher';

	import { PromptFilterWorker } from '$lib/prompt-filters/worker';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const key = 'settings.personal.filters';
	const worker = new PromptFilterWorker();
	onDestroy(() => worker.destroy());

	export let show = false;
	export let rule: PromptFilter | null = null;
	export let save: (rule: PromptFilter) => Promise<boolean>;

	let pattern = '';
	let mode: FilterMode = 'plain';
	let caseSensitive = false;
	let override = false;
	let replacement = '';
	let error = '';
	let saving = false;

	$: if (show) {
		pattern = rule?.pattern ?? '';
		mode = rule?.mode ?? 'plain';
		caseSensitive = rule?.caseSensitive ?? false;
		override = rule?.replacement !== undefined;
		replacement = rule?.replacement ?? '';
		error = '';
	}

	async function submit() {
		const next: PromptFilter = {
			id: rule?.id ?? uuidv4(),
			pattern,
			mode,
			caseSensitive,
			...(override ? { replacement } : {})
		};
		saving = true;
		try {
			try {
				await worker.scan({ ...filterSettings(), rules: [next] }, []);
			} catch (reason) {
				const message = reason instanceof Error ? reason.message : '';
				error = ['empty', 'regex', 'escape'].includes(message) ? message : 'scan';
				return;
			}
			if (await save(next)) show = false;
		} finally {
			saving = false;
		}
	}

	const inputClass =
		'w-full rounded-lg bg-base-50 dark:bg-base-850 px-2 py-1.5 text-sm outline-hidden focus:ring-1 focus:ring-base-400';
</script>

<Modal
	bind:show
	size="sm"
	ariaLabel={$i18n.t(rule ? 'settings.personal.filters.edit' : 'settings.personal.filters.add')}
>
	<div class="flex justify-between px-4 pt-3 pb-2 text-sm font-medium dark:text-base-300">
		<div>{$i18n.t(rule ? 'settings.personal.filters.edit' : 'settings.personal.filters.add')}</div>
		<button type="button" aria-label={$i18n.t('Close')} on:click={() => (show = false)}>
			<XMark className="size-4" />
		</button>
	</div>
	<form class="flex flex-col gap-3 px-4 pb-4" on:submit|preventDefault={submit}>
		<UserSettingField
			label={$i18n.t('settings.personal.filters.mode.label')}
			forId="prompt-filter-mode"
		>
			<select
				id="prompt-filter-mode"
				class={inputClass}
				bind:value={mode}
				on:change={() => (error = '')}
			>
				{#each FILTER_MODES as option}
					<option value={option}>{$i18n.t(`${key}.mode.${option}`)}</option>
				{/each}
			</select>
		</UserSettingField>
		<UserSettingField
			label={$i18n.t('settings.personal.filters.pattern.label')}
			description={mode === 'escapes'
				? $i18n.t('settings.personal.filters.pattern.escapes')
				: mode === 'regex'
					? $i18n.t('settings.personal.filters.pattern.regex')
					: ''}
			forId="prompt-filter-pattern"
		>
			<textarea
				id="prompt-filter-pattern"
				rows="3"
				class={inputClass}
				bind:value={pattern}
				on:input={() => (error = '')}
				aria-invalid={!!error}
				aria-describedby={error ? 'prompt-filter-error' : undefined}
				spellcheck="false"
			></textarea>
			{#if error}
				<p id="prompt-filter-error" role="alert" class="text-xs text-red-600 dark:text-red-400">
					{$i18n.t(`${key}.error.${error}`)}
				</p>
			{/if}
		</UserSettingField>
		<UserSettingRow label={$i18n.t('settings.personal.filters.caseSensitive')} let:labelId>
			<Switch bind:state={caseSensitive} ariaLabelledbyId={labelId} />
		</UserSettingRow>
		<UserSettingRow label={$i18n.t('settings.personal.filters.override.label')} let:labelId>
			<Switch bind:state={override} ariaLabelledbyId={labelId} />
		</UserSettingRow>
		{#if override}
			<UserSettingField
				label={$i18n.t('settings.personal.filters.override.replacement')}
				forId="prompt-filter-replacement"
			>
				<textarea
					id="prompt-filter-replacement"
					rows="2"
					class={inputClass}
					bind:value={replacement}
				></textarea>
			</UserSettingField>
		{/if}
		<div class="flex justify-end">
			<button
				class="flex h-7 items-center gap-1.5 rounded-lg bg-base-900 px-2.5 text-xs text-base-0 disabled:opacity-60 dark:bg-base-100 dark:text-base-900"
				type="submit"
				disabled={saving}
			>
				{$i18n.t(rule ? 'Update' : 'Add')}
				{#if saving}<Spinner className="size-3" />{/if}
			</button>
		</div>
	</form>
</Modal>
