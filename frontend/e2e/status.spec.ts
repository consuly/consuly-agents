import { expect, test } from '@playwright/test';

test('shows that the server is ready, without console errors', async ({ page }) => {
	const errors: string[] = [];
	page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
	page.on('pageerror', (error) => errors.push(error.message));

	await page.goto('/');

	await expect(page.getByRole('status')).toHaveText('The server and its database are ready.');
	await expect(page.getByRole('link', { name: 'Consuly' })).toHaveAttribute(
		'href',
		'https://consuly.ai'
	);
	await expect(page.getByRole('link', { name: 'Get expert help' })).toHaveAttribute(
		'href',
		'https://consuly.ai/contact/'
	);
	expect(errors).toEqual([]);
});

test('shows nothing without the password', async ({ browser }) => {
	const context = await browser.newContext({ httpCredentials: undefined });
	const response = await context.request.get('/');
	expect(response.status()).toBe(401);
	await context.close();
});
