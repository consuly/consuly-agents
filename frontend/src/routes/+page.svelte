<script lang="ts">
	import { onMount } from 'svelte';
	import { fetchStatus, type Status } from '#lib/status.ts';

	const messages: Record<Status | 'checking', string> = {
		checking: 'Checking the server…',
		ready: 'The server and its database are ready.',
		'database-unavailable':
			'The server is running, but its database is unavailable or not migrated.',
		unreachable: 'The server did not answer correctly. Check that it is running.'
	};

	let status = $state<Status | 'checking'>('checking');

	async function check() {
		status = 'checking';
		status = await fetchStatus(window.location.origin);
	}

	onMount(check);
</script>

<svelte:head><title>Consuly</title></svelte:head>

<main>
	<h1>Consuly</h1>
	<p role="status" data-status={status}>{messages[status]}</p>
	<button onclick={check} disabled={status === 'checking'}>Check again</button>
</main>

<footer>
	Built by <a href="https://consuly.ai">Consuly</a> ·
	<a href="https://consuly.ai/contact/">Get expert help</a>
</footer>

<style>
	:global(:root) {
		color-scheme: light dark;
		font-family: system-ui, sans-serif;
	}

	main,
	footer {
		max-width: 40rem;
		margin: 4rem auto;
		padding: 0 1rem;
	}

	footer {
		font-size: 0.875rem;
	}
</style>
