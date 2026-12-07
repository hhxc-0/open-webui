<script lang="ts">
	import { getContext } from 'svelte';
	// @ts-expect-error The installed SortableJS package has no declarations.
	import Sortable from 'sortablejs';
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import {
		getOpenAIProjects,
		verifyPoolKey,
		verifyPoolProject,
		type KeyPool,
		type OpenAIProject,
		type SharedKey
	} from '$lib/apis/openai/keyPools';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Modal from '$lib/components/common/Modal.svelte';
	import SensitiveInput from '$lib/components/common/SensitiveInput.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import EllipsisVertical from '$lib/components/icons/EllipsisVertical.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import AdminSettingField from '../AdminSettingField.svelte';
	import AdminSettingRow from '../AdminSettingRow.svelte';
	import AdminSettingSaveButton from '../AdminSettingSaveButton.svelte';
	import AdminSettingSection from '../AdminSettingSection.svelte';

	const i18n = getContext<any>('i18n');

	export let pool: KeyPool;
	export let creating: boolean;
	export let urls: string[];
	export let connections: Record<string, { key_pool_id?: string; prefix_id?: string }>;
	export let saving: boolean;
	export let onClose: () => void;
	export let onSave: (pool: KeyPool) => Promise<void>;
	export let onDelete: (id: string) => Promise<void>;

	const inputClass =
		'w-full h-7 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden transition-colors placeholder:text-base-300 focus:border-blue-400 dark:border-base-0/[0.04] dark:bg-base-0/[0.03] dark:text-base-300 dark:placeholder:text-base-700 dark:focus:border-blue-500';
	const selectedClass = '!text-base-1000 dark:!text-base-0';
	const placeholderClass = '!text-base-500 dark:!text-base-400';
	const buttonClass =
		'flex h-7 shrink-0 items-center justify-center rounded-lg px-2.5 text-xs font-normal text-base-700 transition enabled:hover:bg-base-100 disabled:cursor-not-allowed disabled:opacity-60 dark:text-base-300 dark:enabled:hover:bg-base-850';
	const presets = {
		high_limit: [
			{ value: 1000000, label: '1M' },
			{ value: 250000, label: '250K' }
		],
		low_limit: [
			{ value: 10000000, label: '10M' },
			{ value: 2500000, label: '2.5M' }
		]
	};
	const defaultRow = (): SharedKey => ({
		id: uuidv4(),
		api_key: '',
		admin_key: '',
		project_id: '',
		high_limit: 1000000,
		low_limit: 10000000
	});

	let type = creating ? '' : 'openai';
	let selectedConnection: string | null = null;
	let projects: Record<string, OpenAIProject[]> = {};
	let customLimits: Record<string, boolean> = {};
	let pending: Record<string, boolean> = {};
	let showDelete = false;

	$: title = creating ? $i18n.t('Add API key pool') : $i18n.t('Edit API key pool');

	const requestClose = () => {
		if (!saving) onClose();
	};

	const run = async (id: string, action: () => Promise<void>) => {
		pending[id] = true;
		try {
			await action();
		} catch (error) {
			toast.error(String(error));
		} finally {
			pending[id] = false;
		}
	};

	const defaultConnection = (poolId: string, baseUrls: string[], configs: typeof connections) => {
		const index = baseUrls.findIndex(
			(url, idx) => (configs[idx] ?? configs[url])?.key_pool_id === poolId
		);
		return index < 0 ? '' : String(index);
	};

	const verifyKey = (id: string, key: string, index: string) =>
		run(id, async () => {
			await verifyPoolKey(localStorage.token, key, index === '' ? null : Number(index));
			toast.success($i18n.t('API key verified'));
		});

	const loadProjects = (row: SharedKey) =>
		run(`${row.id}/projects`, async () => {
			const adminKey = row.admin_key;
			const options = await getOpenAIProjects(localStorage.token, adminKey);
			if (adminKey !== row.admin_key) return;
			projects[row.id] = options;
			if (!options.some(({ id }) => id === row.project_id)) row.project_id = '';
			pool = pool;
		});

	const verifyProject = (row: SharedKey) =>
		run(`${row.id}/admin`, async () => {
			await verifyPoolProject(localStorage.token, row.admin_key, row.project_id);
			toast.success($i18n.t('Admin key verified for the selected project'));
		});

	$: connection = selectedConnection ?? defaultConnection(pool.id, urls, connections);

	const moveRow = (from: number, to: number) => {
		if (from === to || to < 0 || to >= pool.shared_keys.length) return;
		const rows = [...pool.shared_keys];
		rows.splice(to, 0, ...rows.splice(from, 1));
		pool = { ...pool, shared_keys: rows };
	};

	const sortable = (node: HTMLElement) => {
		let originalNextSibling: ChildNode | null = null;
		const instance = new Sortable(node, {
			animation: 150,
			handle: '.model-item-handle',
			onStart: ({ item }: { item: HTMLElement }) => {
				originalNextSibling = item.nextSibling;
			},
			onUpdate: ({
				item,
				oldIndex,
				newIndex
			}: {
				item: HTMLElement;
				oldIndex?: number;
				newIndex?: number;
			}) => {
				if (oldIndex === undefined || newIndex === undefined || oldIndex === newIndex) return;
				// Restore the keyed DOM order before Svelte applies the state change.
				node.insertBefore(item, originalNextSibling);
				moveRow(oldIndex, newIndex);
			}
		});
		return { destroy: () => instance.destroy() };
	};

	const changePreset = (row: SharedKey, group: keyof typeof presets, value: string) => {
		customLimits[`${row.id}/${group}`] = value === 'custom';
		if (value !== 'custom') row[group] = Number(value);
		pool = pool;
	};
</script>

<Modal size="sm" ariaLabel={title} onRequestClose={requestClose}>
	<div class="flex max-h-[calc(100dvh-1.5rem)] flex-col">
		<header class="flex shrink-0 items-center justify-between px-4 pb-2 pt-3 dark:text-base-100">
			<h2 class="text-sm font-medium">{title}</h2>
			<button
				class="self-center disabled:opacity-60"
				type="button"
				on:click={requestClose}
				disabled={saving}
				aria-label={$i18n.t('Close modal')}
			>
				<XMark className="size-4" />
			</button>
		</header>

		<form
			class="flex min-h-0 w-full flex-col pb-4 dark:text-base-200"
			on:submit|preventDefault={() => type === 'openai' && onSave(pool)}
		>
			<fieldset
				class="min-h-0 min-w-0 overflow-y-auto overscroll-contain scrollbar-hover px-4 pb-0.5"
				disabled={saving}
			>
				<AdminSettingSection first>
					<AdminSettingRow label={$i18n.t('Type')} let:labelId>
						<SettingsSelect
							id={`${labelId}-control`}
							bind:value={type}
							selectClassName={type ? selectedClass : placeholderClass}
							required
						>
							<option value="" disabled>{$i18n.t('Select a type')}</option>
							<option value="openai">{$i18n.t('OpenAI')}</option>
						</SettingsSelect>
					</AdminSettingRow>

					{#if type === 'openai'}
						<AdminSettingField label={$i18n.t('Pool name')} forId="api-key-pool-name">
							<input id="api-key-pool-name" class={inputClass} required bind:value={pool.name} />
						</AdminSettingField>

						<AdminSettingField
							label={$i18n.t('Connection for key verification')}
							forId="api-key-pool-verification-connection"
						>
							<SettingsSelect
								id="api-key-pool-verification-connection"
								className="w-full"
								selectClassName={selectedClass}
								value={connection}
								on:change={(event) =>
									(selectedConnection = (event.currentTarget as HTMLSelectElement).value)}
							>
								<option value="">OpenAI (api.openai.com)</option>
								{#each urls as url, index}
									<option value={String(index)}
										>{url}{(connections[index] ?? connections[url])?.prefix_id
											? ` (${(connections[index] ?? connections[url]).prefix_id})`
											: ''}</option
									>
								{/each}
							</SettingsSelect>
						</AdminSettingField>
					{/if}
				</AdminSettingSection>

				{#if type === 'openai'}
					<AdminSettingSection>
						<div>
							<div class="mb-2 flex items-center justify-between gap-4">
								<div class="text-xs text-base-600 dark:text-base-400">
									{$i18n.t('Shared keys')}
								</div>
								<Tooltip content={$i18n.t('Add shared key')}>
									<button
										type="button"
										class="flex size-6 items-center justify-center rounded-lg text-base-400 transition-colors hover:bg-base-1000/5 hover:text-base-700 dark:text-base-600 dark:hover:bg-base-0/5 dark:hover:text-base-300"
										aria-label={$i18n.t('Add shared key')}
										on:click={() => (pool.shared_keys = [...pool.shared_keys, defaultRow()])}
									>
										<Plus />
									</button>
								</Tooltip>
							</div>

							<div class="flex flex-col gap-1.5" use:sortable>
								{#each pool.shared_keys as row, index (row.id)}
									{@const fieldId = `api-key-pool-${row.id}`}
									<div
										class="flex flex-col gap-2 rounded-lg border border-base-100/50 p-2 dark:border-base-850/50"
									>
										<div class="flex items-center gap-1">
											<Tooltip content={$i18n.t('Drag to reorder')}>
												<button
													type="button"
													class="model-item-handle flex h-6 w-3 shrink-0 cursor-move items-center justify-center text-base-400 dark:text-base-600"
													aria-label={$i18n.t('Drag to reorder')}
													on:keydown={(event) => {
														if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
														event.preventDefault();
														moveRow(index, index + (event.key === 'ArrowUp' ? -1 : 1));
													}}
												>
													<EllipsisVertical className="size-3.5" />
												</button>
											</Tooltip>
											<div class="flex-1 text-xs text-base-600 dark:text-base-400">
												{$i18n.t('Shared key #{{position}}', { position: index + 1 })}
											</div>
											<Tooltip content={$i18n.t('Remove')}>
												<button
													type="button"
													class="flex size-6 shrink-0 items-center justify-center text-base-400 opacity-70 transition hover:text-base-700 hover:opacity-100 dark:text-base-600 dark:hover:text-base-300"
													aria-label={$i18n.t('Remove')}
													on:click={() =>
														(pool.shared_keys = pool.shared_keys.filter(({ id }) => id !== row.id))}
												>
													<XMark className="size-3.5" />
												</button>
											</Tooltip>
										</div>

										<AdminSettingField label={$i18n.t('API Key')} forId={`${fieldId}-api-key`}>
											<div class="flex items-center gap-2">
												<SensitiveInput
													id={`${fieldId}-api-key`}
													variant="settings"
													type="password"
													placeholder={$i18n.t('API Key')}
													outerClassName="flex min-w-0 flex-1"
													bind:value={row.api_key}
													screenReader={false}
													required
												/>
												<button
													type="button"
													class={buttonClass}
													disabled={pending[row.id] || !row.api_key.trim()}
													on:click={() => verifyKey(row.id, row.api_key, connection)}
												>
													{$i18n.t('Verify API key')}
												</button>
											</div>
										</AdminSettingField>

										<AdminSettingField label={$i18n.t('Admin key')} forId={`${fieldId}-admin-key`}>
											<div class="flex items-center gap-2">
												<SensitiveInput
													id={`${fieldId}-admin-key`}
													variant="settings"
													type="password"
													placeholder={$i18n.t('Admin key')}
													outerClassName="flex min-w-0 flex-1"
													bind:value={row.admin_key}
													screenReader={false}
													required
												/>
												<button
													type="button"
													class={buttonClass}
													disabled={pending[`${row.id}/projects`] || !row.admin_key.trim()}
													on:click={() => loadProjects(row)}
												>
													{$i18n.t('Load projects')}
												</button>
											</div>
										</AdminSettingField>

										<AdminSettingField
											label={$i18n.t('OpenAI project')}
											forId={`${fieldId}-project`}
										>
											<div class="flex items-center gap-2">
												<SettingsSelect
													id={`${fieldId}-project`}
													className="min-w-0 flex-1"
													selectClassName={row.project_id ? selectedClass : placeholderClass}
													bind:value={row.project_id}
													required
												>
													<option value="">{$i18n.t('Select an OpenAI project')}</option>
													{#if row.project_id && !projects[row.id]?.some(({ id }) => id === row.project_id)}
														<option value={row.project_id}>{row.project_id}</option>
													{/if}
													{#each projects[row.id] ?? [] as project (project.id)}
														<option value={project.id}>{project.name} ({project.id})</option>
													{/each}
												</SettingsSelect>
												<button
													type="button"
													class={buttonClass}
													disabled={pending[`${row.id}/admin`] ||
														!row.admin_key.trim() ||
														!row.project_id}
													on:click={() => verifyProject(row)}
												>
													{$i18n.t('Verify Admin key')}
												</button>
											</div>
										</AdminSettingField>

										<div class="grid grid-cols-2 gap-2">
											{@render limit(row, 'high_limit', $i18n.t('High group daily limit'))}
											{@render limit(row, 'low_limit', $i18n.t('Low group daily limit'))}
										</div>
									</div>
								{/each}
							</div>
						</div>

						<AdminSettingField label={$i18n.t('Protected key')} forId="api-key-pool-protected-key">
							<div class="flex items-center gap-2">
								<SensitiveInput
									id="api-key-pool-protected-key"
									variant="settings"
									type="password"
									placeholder={$i18n.t('Protected key')}
									outerClassName="flex min-w-0 flex-1"
									bind:value={pool.protected_key}
									screenReader={false}
									required
								/>
								<button
									type="button"
									class={buttonClass}
									disabled={pending[pool.id] || !pool.protected_key.trim()}
									on:click={() => verifyKey(pool.id, pool.protected_key, connection)}
								>
									{$i18n.t('Verify protected key')}
								</button>
							</div>
						</AdminSettingField>
					</AdminSettingSection>
				{/if}
			</fieldset>

			<div class="flex shrink-0 items-center justify-between px-4 pt-3">
				{#if !creating}
					<button
						class="px-1 py-1.5 text-xs text-base-500 transition hover:text-base-700 hover:underline disabled:opacity-60 dark:text-base-400 dark:hover:text-base-200"
						type="button"
						disabled={saving}
						on:click={() => (showDelete = true)}
					>
						{$i18n.t('Delete')}
					</button>
				{/if}
				<div class="ms-auto">
					<AdminSettingSaveButton loading={saving} disabled={saving || !type} />
				</div>
			</div>
		</form>
	</div>
</Modal>

<ConfirmDialog
	bind:show={showDelete}
	title={$i18n.t('Delete API key pool')}
	confirmLabel={$i18n.t('Delete')}
	onConfirm={() => onDelete(pool.id)}
/>

{#snippet limit(row: SharedKey, group: keyof typeof presets, label: string)}
	{@const custom =
		customLimits[`${row.id}/${group}`] ?? !presets[group].some(({ value }) => row[group] === value)}
	{@const id = `api-key-pool-${row.id}-${group}`}
	<AdminSettingField {label} forId={id}>
		<SettingsSelect
			{id}
			className="w-full"
			selectClassName={selectedClass}
			value={custom ? 'custom' : String(row[group])}
			on:change={(event) =>
				changePreset(row, group, (event.currentTarget as HTMLSelectElement).value)}
		>
			{#each presets[group] as preset}
				<option value={String(preset.value)}>{preset.label}</option>
			{/each}
			<option value="custom">{$i18n.t('Custom')}</option>
		</SettingsSelect>
		{#if custom}
			<input
				type="number"
				min="1"
				step="1"
				max={Number.MAX_SAFE_INTEGER}
				required
				class={`mt-1 ${inputClass}`}
				aria-label={label}
				bind:value={row[group]}
			/>
		{/if}
	</AdminSettingField>
{/snippet}
