<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import { getOpenAIConfig } from '$lib/apis/openai';
	import { getKeyPools, saveKeyPools, type KeyPool } from '$lib/apis/openai/keyPools';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Cog6 from '$lib/components/icons/Cog6.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import PoolEditor from './ApiKeys/PoolEditor.svelte';

	const i18n = getContext<any>('i18n');

	let pools: KeyPool[] | null = null;
	let urls: string[] = [];
	let connections: Record<string, { key_pool_id?: string; prefix_id?: string }> = {};
	let editor: { pool: KeyPool; creating: boolean } | null = null;
	let loading = true;
	let saving = false;

	onMount(async () => {
		try {
			const [saved, config] = await Promise.all([
				getKeyPools(localStorage.token),
				getOpenAIConfig(localStorage.token)
			]);
			pools = saved;
			urls = config.OPENAI_API_BASE_URLS ?? [];
			connections = config.OPENAI_API_CONFIGS ?? {};
		} catch (error) {
			toast.error(String(error));
		} finally {
			loading = false;
		}
	});

	const openEditor = (pool?: KeyPool) => {
		editor = pool
			? { pool: structuredClone(pool), creating: false }
			: { pool: { id: uuidv4(), name: '', shared_keys: [], protected_key: '' }, creating: true };
	};

	const closeEditor = () => {
		editor = null;
	};

	const updatePools = async (next: KeyPool[]) => {
		if (saving) return;
		saving = true;
		try {
			pools = await saveKeyPools(localStorage.token, next);
			toast.success($i18n.t('Settings saved successfully!'));
			closeEditor();
		} catch (error) {
			toast.error(String(error));
		} finally {
			saving = false;
		}
	};

	const save = async (pool: KeyPool) => {
		if (!pools || !editor) return;
		await updatePools(
			editor.creating ? [...pools, pool] : pools.map((item) => (item.id === pool.id ? pool : item))
		);
	};

	const remove = async (id: string) => {
		if (pools) await updatePools(pools.filter((pool) => pool.id !== id));
	};
</script>

{#if editor}
	<PoolEditor
		pool={editor.pool}
		creating={editor.creating}
		{urls}
		{connections}
		{saving}
		onClose={closeEditor}
		onSave={save}
		onDelete={remove}
	/>
{/if}

<div class="flex h-full min-h-0 flex-col text-sm">
	<h2 class="mb-4 text-sm font-medium text-base-900 dark:text-base-0">{$i18n.t('API Keys')}</h2>

	<div class="min-h-0 flex-1 overflow-y-auto scrollbar-hover pr-1.5">
		{#if loading}
			<div class="flex h-full justify-center">
				<div class="my-auto"><Spinner className="size-6" /></div>
			</div>
		{:else if pools}
			<AdminSettingSection first>
				<div>
					<div class="mb-2 flex items-center justify-between gap-4">
						<div class="text-xs text-base-600 dark:text-base-400">{$i18n.t('API key pools')}</div>
						<Tooltip content={$i18n.t('Add API key pool')}>
							<button
								aria-label={$i18n.t('Add API key pool')}
								class="flex size-6 items-center justify-center rounded-lg text-base-400 transition-colors hover:bg-base-1000/5 hover:text-base-700 dark:text-base-600 dark:hover:bg-base-0/5 dark:hover:text-base-300"
								type="button"
								on:click={() => openEditor()}
							>
								<Plus />
							</button>
						</Tooltip>
					</div>

					{#if pools.length}
						<ul class="flex flex-col gap-1.5">
							{#each pools as pool (pool.id)}
								<li class="group/setting-row flex w-full items-center gap-2">
									<button
										class="flex min-w-0 flex-1 cursor-pointer items-center gap-3 bg-transparent text-left text-base-600 transition-colors duration-150 group-hover/setting-row:text-base-900 group-focus-within/setting-row:text-base-900 dark:text-base-400 dark:group-hover/setting-row:text-white dark:group-focus-within/setting-row:text-white"
										type="button"
										data-pool-id={pool.id}
										on:click={() => openEditor(pool)}
									>
										<span class="min-w-0 flex-1 truncate">{pool.name}</span>
										<span class="shrink-0 text-xs text-base-500">{$i18n.t('OpenAI')}</span>
									</button>
									<Tooltip content={$i18n.t('Configure')} className="self-start">
										<button
											class="flex size-6 items-center justify-center rounded-lg text-base-400 transition-colors hover:text-base-700 dark:text-base-600 dark:hover:text-base-300"
											aria-label={$i18n.t('Configure {{name}}', { name: pool.name })}
											type="button"
											on:click={() => openEditor(pool)}
										>
											<Cog6 />
										</button>
									</Tooltip>
								</li>
							{/each}
						</ul>
					{:else}
						<p class="text-xs text-base-500">{$i18n.t('No API key pools')}</p>
					{/if}
				</div>
			</AdminSettingSection>
		{/if}
	</div>
</div>
