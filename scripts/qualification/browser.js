// Playwright CLI run-code in an isolated Chromium instance. No external connector.
async (page) => {
	const origin = 'http://127.0.0.1:8090';
	const nativeCheck = page.url().endsWith('#webmcp');
	const admin = (path) => page.goto(origin + '/wp-admin/' + path);
	const capture = (name) => page.screenshot({ path: name + '.png' });
	const check = (value, cause) => {
		if (!value) throw new Error(cause);
	};
	const exceptions = [];
	page.on('pageerror', error => exceptions.push(error.message));
	page.setDefaultTimeout(15000);
	await page.getByLabel('Username or Email Address').fill('reviewer');
	await page.getByRole('textbox', { name: 'Password' }).fill('local-only');
	await page.getByRole('button', { name: 'Log In' }).click();
	await page.waitForURL(origin + '/wp-admin/');

	await admin('options-general.php?page=ai-wp-admin');
	await page.getByRole('checkbox', { name: 'WebMCP' }).waitFor();
	const draft = await page.evaluate(async () => {
		const posts = await wp.apiFetch({path: '/wp/v2/posts?status=draft&search=Trail%20report'});
		return posts.find(post => post.title.rendered === 'Trail report').id;
	});
	if (nativeCheck) {
		await admin('post.php?post=' + draft + '&action=edit');
		await page.waitForFunction(async () => (await document.modelContext.getTools())
			.some(tool => tool.name === 'editor-get-document'));
		const native = await page.evaluate(async () => {
			const tools = await document.modelContext.getTools();
			const read = tools.find(tool => tool.name === 'editor-get-document');
			const result = JSON.parse(await document.modelContext.executeTool(read, {}));
			const post = JSON.parse(result.content[0].text);
			return {operations: tools.map(t => t.name), origin: read.origin, post: post.postId, status: post.status};
		});
		check(native.origin === origin && native.post === draft && native.status === 'draft', 'Native WebMCP read');
		check(!exceptions.length, exceptions.join(', '));
		return {checked: true, flag: '--enable-blink-features=WebMCP', native};
	}
	const enabled = await page.getByRole('checkbox', { checked: true }).count();
	check(enabled === 29, 'Expected 29 enabled features');
	await capture('settings');
	await admin('options-connectors.php');
	await page.getByRole('group', { name: 'Codex', exact: true }).getByText('Connected', { exact: true }).waitFor();
	await capture('connector');

	await admin('tools.php?page=ai-abilities-explorer');
	await page.getByRole('searchbox', { name: 'Search Abilities' }).fill('Title');
	await page.getByRole('link', { name: 'Title Generation' }).click();
	await page.getByRole('heading', { name: 'Output Schema' }).waitFor();
	await capture('abilities');
	await admin('tools.php?page=ai-mcp-access');
	await page.getByRole('searchbox', { name: 'Search', exact: true }).fill('ai/title-generation');
	check(await page.getByRole('checkbox', { name: 'Expose ai/title-generation over MCP' }).isChecked(), 'Title hidden');
	await capture('mcp');

	await admin('post.php?post=' + draft + '&action=edit');
	const welcome = page.getByRole('dialog', { name: 'Welcome to the editor' });
	const generate = page.getByRole('button', {name: 'Generate excerpt'});
	await welcome.or(generate).first().waitFor();
	if (await welcome.isVisible()) await welcome.getByRole('button', {name: 'Close'}).click();
	await generate.waitFor();
	const web = await page.evaluate(async () => {
		const tools = window.wpai.webmcp.getTools();
		const read = await tools.find(tool => tool.name === 'editor-get-document').execute({});
		return {
			operations: tools.map(tool => tool.name),
			post: JSON.parse(read.content[0].text).postId,
			native: !!(document.modelContext || navigator.modelContext),
		};
	});
	check(web.post === draft, 'WebMCP read a different document');
	await generate.click();
	await page.getByText('Walking the Lake Trail', {exact: true}).first().waitFor();
	await capture('excerpt');
	await page.evaluate(() => wp.data.dispatch('core/editor').editPost({excerpt: ''}));

	await admin('tools.php?page=ai-request-logs');
	await page.getByText('codex:responses/text', {exact: true}).first().waitFor();
	const result = await page.evaluate(async () => {
		const name = 'ai/title-generation';
		const tool = 'mcp-adapter-execute-ability';
		const path = '/mcp/mcp-adapter-default-server';
		const sessionRevision = '2025-11-25';
		const revision = '2026-07-28';
		const post = (method, params, headers, parse = true) => wp.apiFetch({
			path, headers, method: 'POST', parse, data: {jsonrpc: '2.0', id: 1, method, params},
		});
		const call = (session) => post('tools/call', {
			name: tool, arguments: {ability_name: name, parameters: {content: 'Trail work by the lake.'}},
			...(!session && {_meta: {'io.modelcontextprotocol/protocolVersion': revision,
				'io.modelcontextprotocol/clientCapabilities': {}}}),
		}, session ? {'Mcp-Protocol-Version': sessionRevision, 'Mcp-Session-Id': session}
			: {'Mcp-Protocol-Version': revision, 'Mcp-Method': 'tools/call', 'Mcp-Name': tool});
		const toggle = (value) => wp.apiFetch({
			path: '/ai/v1/mcp/settings', method: 'POST', data: {overrides: {[name]: value}},
		});
		let hidden;
		try {
			await toggle(false);
			const reply = await call();
			hidden = reply.result.isError && reply.result.content[0].text.includes('not found');
		} finally {
			await toggle(null);
		}
		const init = await post('initialize', {
			protocolVersion: sessionRevision, capabilities: {}, clientInfo: {name: 'fixture', version: '1'},
		}, {}, false);
		const session = init.headers.get('Mcp-Session-Id');
		if (!session || (await init.json()).result.protocolVersion !== sessionRevision) throw new Error('MCP handshake');
		const titles = [];
		for (const id of [session, null]) {
			const reply = await call(id);
			if (reply.result.isError || !reply.result.structuredContent.success) throw new Error('MCP title failed');
			titles.push(reply.result.structuredContent.data.title);
		}
		const feeds = [];
		for (const uri of ['/?feed=markdown', '/?p=1&output_format=markdown']) {
			const response = await fetch(uri);
			feeds.push(response.ok && response.headers.get('Content-Type').startsWith('text/markdown')
				&& (await response.text()).includes('Hello world!'));
		}
		const actor = (await wp.apiFetch({path: '/wp/v2/users/me'})).id;
		const logs = await wp.apiFetch({path: '/ai/v1/logs?provider=codex&per_page=3'});
		const ids = logs.filter(row => row.user_id === actor && row.operation === 'codex:responses/text'
			&& row.provider === 'codex' && row.type === 'ai_client' && row.status === 'success'
			&& row.model === 'codex-consumer-fixture').map(row => row.context.request_id);
		return {actor, ids, hidden, titles, feeds};
	});
	check(result.hidden && result.titles.every(t => t === 'Walking the Lake Trail'), 'MCP exposure or transport');
	check(result.feeds.every(Boolean), 'Markdown feeds');
	check(result.ids.length === 3 && new Set(result.ids).size === 3, 'Request Log attribution');
	await page.reload();
	await page.getByText('codex:responses/text', {exact: true}).first().waitFor();
	await capture('logs');
	check(!exceptions.length, exceptions.join(', '));
	return {checked: true, enabled, web, ...result};
}
