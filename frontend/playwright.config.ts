import { defineConfig } from '@playwright/test';

// Tests the real image: start it with `make up` first.
export default defineConfig({
	testDir: 'e2e',
	forbidOnly: !!process.env.CI,
	use: {
		baseURL: process.env.CONSULY_URL ?? 'http://127.0.0.1:8000',
		// Set to "chrome" or "chromium" to use an installed browser.
		channel: process.env.PLAYWRIGHT_CHANNEL
	}
});
