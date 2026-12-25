import { defineConfig } from '@playwright/test';

// Tests the real image: start it with `make up` first. It uses the same password.
if (!process.env.CONSULY_PASSWORD) process.loadEnvFile('../.env');

export default defineConfig({
	testDir: 'e2e',
	forbidOnly: !!process.env.CI,
	use: {
		baseURL: process.env.CONSULY_URL ?? 'http://127.0.0.1:8000',
		httpCredentials: { username: 'e2e', password: process.env.CONSULY_PASSWORD ?? '' },
		// Set to "chrome" or "chromium" to use an installed browser.
		channel: process.env.PLAYWRIGHT_CHANNEL
	}
});
