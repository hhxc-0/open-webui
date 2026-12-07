import { OPENAI_API_BASE_URL } from '$lib/constants';

export type SharedKey = {
	id: string;
	api_key: string;
	admin_key: string;
	project_id: string;
	high_limit: number;
	low_limit: number;
};

export type KeyPool = {
	id: string;
	name: string;
	shared_keys: SharedKey[];
	protected_key: string;
};

export type OpenAIProject = { id: string; name: string };

type Pause = { paused_until: number | null };
export type KeyPoolStatus = Pause &
	(
		| { assignment: 'protected' | 'unassigned' }
		| {
				assignment: 'shared';
				position: number;
				high_used: number | null;
				low_used: number | null;
				high_limit: number;
				low_limit: number;
				stale: boolean;
		  }
	);

const request = async <T>(token: string, path = '', method = 'GET', body?: unknown): Promise<T> => {
	const response = await fetch(`${OPENAI_API_BASE_URL}/key-pools${path}`, {
		method,
		headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
		body: body === undefined ? undefined : JSON.stringify(body)
	});
	const data = await response.json();
	if (!response.ok) {
		throw new Error(
			typeof data?.detail === 'string' ? data.detail : 'OpenAI API key pool request failed'
		);
	}
	return data;
};

export const getKeyPools = (token: string) => request<KeyPool[]>(token);
export const getKeyPoolOptions = (token: string) =>
	request<Pick<KeyPool, 'id' | 'name'>[]>(token, '/options');
export const saveKeyPools = (token: string, pools: KeyPool[]) =>
	request<KeyPool[]>(token, '', 'PUT', pools);
export const getOpenAIProjects = (token: string, admin_key: string) =>
	request<OpenAIProject[]>(token, '/projects', 'POST', { admin_key });
export const verifyPoolProject = (token: string, admin_key: string, project_id: string) =>
	request(token, '/verify-project', 'POST', { admin_key, project_id });
export const verifyPoolKey = (token: string, key: string, connection_index: number | null) =>
	request(token, '/verify-key', 'POST', { key, connection_index });
export const getKeyPoolStatus = (token: string, chat_id: string, model_ids: string[]) =>
	request<KeyPoolStatus[]>(token, '/status', 'POST', { chat_id, model_ids });
