import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vitest/config';

const api = 'http://127.0.0.1:8000';

export default defineConfig({
	plugins: [
		sveltekit({
			adapter: adapter({ strict: true }),
			csp: {
				mode: 'hash',
				directives: {
					'default-src': ['self'],
					// SvelteKit's screen-reader announcer uses a style attribute.
					'style-src-attr': ['unsafe-inline'],
					'object-src': ['none'],
					'base-uri': ['none'],
					'form-action': ['self']
				}
			}
		})
	],
	server: { proxy: { '/healthz': api, '/readyz': api } },
	test: { include: ['src/**/*.test.ts'] }
});
