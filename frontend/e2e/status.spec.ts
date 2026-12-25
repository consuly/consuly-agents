import { expect, test } from '@playwright/test';

test('shows that the server is ready, without console errors', async ({ page }) => {
	const errors: string[] = [];
	page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
	page.on('pageerror', (error) => errors.push(error.message));

	await page.goto('/');

	await expect(page.getByRole('status')).toHaveText('The server and its database are ready.');
	expect(errors).toEqual([]);
});
