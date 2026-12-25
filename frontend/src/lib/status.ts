import createClient from 'openapi-fetch';
import type { paths } from './schema';

export type Status = 'ready' | 'database-unavailable' | 'unreachable';

/** Ask the server whether it and its database are working. */
export async function fetchStatus(baseUrl: string, fetcher = fetch): Promise<Status> {
	const client = createClient<paths>({ baseUrl, fetch: fetcher });
	try {
		const { response } = await client.GET('/readyz');
		if (response.ok) return 'ready';
		return response.status === 503 ? 'database-unavailable' : 'unreachable';
	} catch {
		return 'unreachable';
	}
}
