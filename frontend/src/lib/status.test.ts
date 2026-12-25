import { expect, test } from 'vitest';
import { fetchStatus } from './status';

const reply = (status: number) => async () =>
	new Response('{"status":"ok"}', { status, headers: { 'content-type': 'application/json' } });

test.each([
	[200, 'ready'],
	[503, 'database-unavailable'],
	[500, 'unreachable']
])('HTTP %i means %s', async (code, expected) => {
	expect(await fetchStatus('http://test', reply(code))).toBe(expected);
});

test('a network failure means unreachable', async () => {
	const failing = async () => {
		throw new TypeError('network');
	};
	expect(await fetchStatus('http://test', failing)).toBe('unreachable');
});
