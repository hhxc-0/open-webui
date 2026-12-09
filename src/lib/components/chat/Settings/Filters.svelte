<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import { settings } from '$lib/stores';
	import Switch from '$lib/components/common/Switch.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import Trash from '$lib/components/icons/Trash.svelte';
	import UserSettingField from './UserSettingField.svelte';
	import UserSettingRow from './UserSettingRow.svelte';
	import UserSettingSection from './UserSettingSection.svelte';
	import FilterModal from './Filters/FilterModal.svelte';
	import {
		FILTER_DELAY,
		filterSettings,
		type FilterMatch,
		type PromptFilter,
		type PromptFilters
	} from '$lib/prompt-filters/matcher';
	import { PromptFilterWorker } from '$lib/prompt-filters/worker';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const key = 'settings.personal.filters';

	export let saveSettings: (value: { promptFilters: PromptFilters }) => Promise<void>;

	const worker = new PromptFilterWorker();
	let saving = false;
	let show = false;
	let selected: PromptFilter | null = null;
	let replacement = '';
	let persistedReplacement: string | undefined;
	let sample = '';
	let matches: FilterMatch[] = [];
	let previewError = false;
	let previewTimer: ReturnType<typeof setTimeout>;
	let revision = 0;

	$: filters = filterSettings($settings.promptFilters);
	$: if (filters.defaultReplacement !== persistedReplacement) {
		persistedReplacement = filters.defaultReplacement;
		replacement = filters.defaultReplacement;
	}
	$: schedulePreview(sample, filters);

	function schedulePreview(text: string, options: PromptFilters) {
		const current = ++revision;
		clearTimeout(previewTimer);
		matches = [];
		previewError = false;
		if (!text || !options.rules.length) return;
		previewTimer = setTimeout(async () => {
			try {
				const [result] = await worker.scan(options, [{ text }]);
				if (current === revision) matches = result.matches ?? [];
			} catch {
				if (current === revision) previewError = true;
			}
		}, FILTER_DELAY);
	}

	onDestroy(() => {
		revision++;
		clearTimeout(previewTimer);
		worker.destroy();
	});

	async function update(value: Partial<PromptFilters>) {
		if (saving) return false;
		saving = true;
		try {
			await saveSettings({ promptFilters: { ...filters, ...value } });
			return true;
		} catch {
			replacement = filters.defaultReplacement;
			return false;
		} finally {
			saving = false;
		}
	}

	function saveRule(rule: PromptFilter) {
		const rules = filters.rules.some((item) => item.id === rule.id)
			? filters.rules.map((item) => (item.id === rule.id ? rule : item))
			: [...filters.rules, rule];
		return update({ rules });
	}

	const fieldClass =
		'w-full rounded-lg bg-base-50 px-2 py-1.5 text-xs outline-hidden focus:ring-1 focus:ring-base-400 dark:bg-base-850';
</script>

<div id="tab-filters" class="flex h-full flex-col text-sm">
	<h2 class="mb-4 text-sm font-medium text-base-900 dark:text-base-0">
		{$i18n.t('settings.personal.filters.title')}
	</h2>
	<div class="min-h-0 flex-1 overflow-y-auto scrollbar-hover pr-1.5">
		<UserSettingSection first>
			<UserSettingRow
				label={$i18n.t('settings.personal.filters.scope.label')}
				description={$i18n.t('settings.personal.filters.scope.description')}
				let:labelId
			>
				<select
					aria-labelledby={labelId}
					class="rounded-lg bg-base-50 p-1 text-xs dark:bg-base-850"
					value={filters.scope}
					disabled={saving}
					on:change={(event) =>
						update({ scope: event.currentTarget.value === 'all' ? 'all' : 'external' })}
				>
					<option value="external">{$i18n.t('External')}</option>
					<option value="all">{$i18n.t('All')}</option>
				</select>
			</UserSettingRow>
			<form
				class="flex items-end gap-2"
				on:submit|preventDefault={() => update({ defaultReplacement: replacement })}
			>
				<UserSettingField
					className="flex-1"
					label={$i18n.t('settings.personal.filters.defaultReplacement')}
					forId="prompt-filter-default"
				>
					<input
						id="prompt-filter-default"
						class={fieldClass}
						bind:value={replacement}
						autocomplete="off"
					/>
				</UserSettingField>
				<button
					type="submit"
					disabled={saving || replacement === filters.defaultReplacement}
					class="rounded-lg bg-base-100 px-2 py-1.5 text-xs disabled:opacity-50 dark:bg-base-800"
				>
					{$i18n.t('Save')}
				</button>
			</form>
			<UserSettingRow
				label={$i18n.t('settings.personal.filters.files.label')}
				description={$i18n.t('settings.personal.filters.files.description')}
				let:labelId
			>
				<Switch
					state={filters.filterTextFiles}
					disabled={saving}
					ariaLabelledbyId={labelId}
					on:change={(event) => update({ filterTextFiles: event.detail })}
				/>
			</UserSettingRow>
		</UserSettingSection>
		<UserSettingSection title={$i18n.t('settings.personal.filters.rules')}>
			<div class="mb-2 flex justify-end">
				<button
					type="button"
					class="flex items-center gap-1 rounded-lg px-1.5 py-1 text-xs text-base-500 hover:text-base-900 dark:hover:text-base-0"
					on:click={() => {
						selected = null;
						show = true;
					}}
				>
					<Plus className="size-3.5" />
					{$i18n.t('settings.personal.filters.add')}
				</button>
			</div>
			{#if !filters.rules.length}
				<p class="text-xs text-base-500">{$i18n.t('settings.personal.filters.empty')}</p>
			{/if}
			{#each filters.rules as rule (rule.id)}
				<div
					class="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-base-50 dark:hover:bg-base-850"
				>
					<button
						type="button"
						class="min-w-0 flex-1 text-left"
						on:click={() => {
							selected = rule;
							show = true;
						}}
					>
						<div class="truncate text-xs">{rule.pattern}</div>
						<div class="text-[0.6875rem] text-base-500">{$i18n.t(`${key}.mode.${rule.mode}`)}</div>
					</button>
					<button
						type="button"
						class="rounded p-1 text-base-500 hover:text-red-500"
						aria-label={$i18n.t('settings.personal.filters.remove')}
						disabled={saving}
						on:click={() => update({ rules: filters.rules.filter((item) => item.id !== rule.id) })}
					>
						<Trash className="size-3.5" />
					</button>
				</div>
			{/each}
		</UserSettingSection>
		<UserSettingSection>
			<UserSettingField
				label={$i18n.t('settings.personal.filters.test.label')}
				description={$i18n.t('settings.personal.filters.test.description')}
				forId="prompt-filter-test"
			>
				<textarea
					id="prompt-filter-test"
					class={fieldClass}
					rows="4"
					bind:value={sample}
					spellcheck="false"
				></textarea>
			</UserSettingField>
			{#if previewError}
				<p role="alert" class="text-xs text-red-600 dark:text-red-400">
					{$i18n.t('settings.personal.filters.error.scan')}
				</p>
			{:else if sample}
				<div
					class="whitespace-pre-wrap break-words rounded-lg border border-base-100 p-2 text-xs dark:border-base-800"
					aria-label={$i18n.t('settings.personal.filters.test.highlighted')}
					aria-live="polite"
				>
					{#each matches as match, index}{sample.slice(
							matches[index - 1]?.end ?? 0,
							match.start
						)}<mark
							class="rounded-sm bg-yellow-200 text-base-900 dark:bg-yellow-700 dark:text-white"
							>{sample.slice(match.start, match.end)}</mark
						>{/each}{sample.slice(matches.at(-1)?.end ?? 0)}
				</div>
			{/if}
		</UserSettingSection>
	</div>
</div>
<FilterModal bind:show rule={selected} save={saveRule} />
