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

	// Workflow pass: real cookies, nonces and UI checked against stored WordPress state.
	// browser.php simulates every runtime call, so this reports browser evidence only.
	// From here on, browser.php records text calls apart from the three IDs above.
	await page.context().addCookies([{name: 'codex_browser_phase', value: 'workflows', url: origin}]);
	const actor = result.actor;
	const logRows = () => page.evaluate(async (user) => {
		const rows = [];
		for (let number = 1; ; number++) {
			const batch = await wp.apiFetch({path: `/ai/v1/logs?provider=codex&user_id=${user}&per_page=100&page=${number}`});
			rows.push(...batch);
			if (batch.length < 100) return rows;
		}
	}, actor);
	const known = new Set((await logRows()).map(row => row.id));
	const workspace = async (tab = page) => {
		await tab.goto(origin + '/wp-admin/admin.php?page=ai-workspace');
		await tab.getByRole('region', {name: 'Conversation transcript'}).waitFor();
	};
	const useScope = async (label) => {
		const scope = page.getByRole('button', {name: 'Context scope'});
		if (!(await scope.textContent()).includes(label)) {
			await scope.click();
			await page.getByRole('menuitemradio', {name: new RegExp(label)}).click();
		}
		check((await scope.textContent()).includes(label), 'Workspace scope ' + label);
	};
	const reply = (text, tab = page) => tab.getByRole('article', {name: 'Assistant response'}).filter({hasText: text});
	const send = async (message, expected, tab = page) => {
		await tab.getByRole('textbox', {name: 'Message'}).fill(message);
		await tab.getByRole('button', {name: 'Send'}).click();
		if (expected) await reply(expected, tab).waitFor({timeout: 30000});
	};
	const chat = () => new URL(page.url()).searchParams.get('chat');
	// Short drafts have no Generate excerpt button, so wait for the editor to load the post itself.
	const openEditor = async (url, id) => {
		await page.goto(url);
		await page.waitForFunction((post) => window.wp?.data?.select('core/editor')?.getCurrentPostId() === post, id);
		await page.evaluate(() => wp.data.dispatch('core/preferences').set('core/edit-post', 'welcomeGuide', false));
		await welcome.waitFor({state: 'hidden'});
	};
	const stored = (id) => page.evaluate((conversation) => wp.apiFetch({path: '/ai/v1/workspace/conversations/' + conversation}), id);
	const title = (id) => page.evaluate(async (post) => (await wp.apiFetch({path: `/wp/v2/posts/${post}?context=edit`})).title.raw, id);

	await workspace();
	const drafts = await page.evaluate(async () => Object.fromEntries(
		(await wp.apiFetch({path: '/wp/v2/posts?status=draft&per_page=100&context=edit'})).map(post => [post.title.raw, post.id])));
	const nonce = await page.evaluate(async () => {
		const call = async (headers) => {
			const response = await fetch('/index.php?rest_route=' + encodeURIComponent('/ai/v1/workspace/messages'), {
				method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', ...headers},
				body: JSON.stringify({scope: 'general', message: 'BROWSER-NONCE must never reach the model.'}),
			});
			return [response.status, (await response.json().catch(() => ({}))).code].join(' ');
		};
		return {missing: await call({}), invalid: await call({'X-WP-Nonce': 'invalid0nce'})};
	});
	check(nonce.missing === '401 rest_forbidden' && nonce.invalid === '403 rest_cookie_invalid_nonce', 'Workspace nonce');
	check((await logRows()).length === known.size, 'A Workspace request without a valid nonce reached Codex');

	// General: history, Stop, a second tab and reload, all on one stored conversation.
	// Each simulated reply counts the user turns it received.
	await useScope('General Knowledge');
	await send('Remember the phrase amber heron.', 'BROWSER-GENERAL-REPLY-1');
	const general = chat();
	await send('BROWSER-SLOW Tell me a long story.');
	const stop = page.getByRole('button', {name: 'Stop'});
	await stop.waitFor();
	await page.waitForTimeout(1000);
	await stop.click();
	await page.getByText('You stopped this response. It is incomplete.').first().waitFor();
	// PHP cannot abort the provider call in flight. Wait for the runner to record the cancelled turn.
	let entries = [];
	for (let i = 0; i < 40 && !(entries.length === 2 && entries[1].status === 'cancelled'); i++) {
		await page.waitForTimeout(500);
		entries = (await stored(general)).entries;
	}
	check(entries.length === 2 && entries[1].status === 'cancelled', 'The stopped turn was not cancelled');
	await send('Are you still there?', 'BROWSER-GENERAL-REPLY-3');
	const second = await page.context().newPage();
	second.on('pageerror', error => exceptions.push(error.message));
	await second.goto(page.url());
	await reply('BROWSER-GENERAL-REPLY-3', second).waitFor();
	await send('This is the second tab.', 'BROWSER-GENERAL-REPLY-4', second);
	await second.close();
	// The first tab never displayed that turn, yet its next reply counts it from stored history.
	await send('Back in the first tab.', 'BROWSER-GENERAL-REPLY-5');
	await page.reload();
	await reply('BROWSER-GENERAL-REPLY-5').waitFor();
	const transcript = await page.getByRole('article').allTextContents();
	check(!transcript.some(text => text.includes('BROWSER-GENERAL-REPLY-2')), 'The stopped reply was displayed');
	check(await page.getByText('5 turns in this conversation.').isVisible(), 'General turns after reload');
	check((await page.getByRole('button', {name: 'Context scope'}).textContent()).includes('General Knowledge'), 'General scope after reload');
	const generalTurns = (await stored(general)).entries;
	check(generalTurns.map(entry => entry.status).join() === 'complete,cancelled,complete,complete,complete'
		&& generalTurns.every(entry => !(entry.tool_calls || []).length), 'Stored General turns');
	await capture('workspace-general');

	// Site: a read, then approve, decline and a stale change, then a dismissed question.
	const site = [];
	const siteTurn = async (message, expected) => {
		await workspace();
		await useScope('Site Context');
		await send(message, expected);
	};
	const proposal = page.locator('section.ai-workspace__proposal').last();
	const apply = proposal.getByRole('button', {name: 'Apply 1 change'});
	await siteTurn('What is this site called?', 'BROWSER-SITE-ANSWER');
	site.push(chat());
	check((await reply('BROWSER-SITE-ANSWER').textContent()).includes('ai/get-site-info — success'), 'Site Context read');
	await siteTurn('Rename the draft Original title to Lake Trail');
	await apply.waitFor({timeout: 30000});
	site.push(chat());
	check(await title(drafts['Original title']) === 'Original title', 'A proposal changed the post before approval');
	await apply.click();
	await reply('BROWSER-PROPOSAL-APPLIED').waitFor({timeout: 30000});
	check((await proposal.textContent()).includes('Updated 1 change'), 'Approval outcome');
	check(await title(drafts['Original title']) === 'Lake Trail', 'Approved title');
	const handoff = await proposal.getByRole('link', {name: 'Open in the editor'}).getAttribute('href');
	check(handoff.endsWith(`post.php?post=${drafts['Original title']}&action=edit`), 'Editor handoff link');
	await capture('workspace-approved');
	await siteTurn('Rename the draft Kept title to Discarded title');
	await proposal.getByRole('button', {name: 'Discard'}).click({timeout: 30000});
	site.push(chat());
	await reply('BROWSER-PROPOSAL-DISCARDED').waitFor({timeout: 30000});
	check(await page.getByText('Discarded. Nothing was changed.').first().isVisible(), 'Discard outcome');
	check(await title(drafts['Kept title']) === 'Kept title', 'A declined proposal changed the post');
	await siteTurn('Rename the draft Stale title to Never applied');
	await apply.waitFor({timeout: 30000});
	site.push(chat());
	await page.evaluate((post) => wp.apiFetch({path: `/wp/v2/posts/${post}`, method: 'POST', data: {title: 'Edited elsewhere'}}),
		drafts['Stale title']);
	await apply.click();
	await reply('BROWSER-PROPOSAL-STALE').waitFor({timeout: 30000});
	check((await proposal.textContent()).includes('Changed since proposed'), 'Stale outcome');
	check(await title(drafts['Stale title']) === 'Edited elsewhere', 'A stale proposal overwrote a newer edit');
	await siteTurn('BROWSER-ASK Pick a header color for me.');
	const region = page.getByRole('region', {name: 'Conversation transcript'});
	const dismiss = region.getByRole('button', {name: 'Dismiss question'});
	await dismiss.waitFor({timeout: 30000});
	site.push(chat());
	check(await region.getByText('Which color should the header be?').isVisible()
		&& await region.getByRole('button', {name: 'Blue'}).isVisible(), 'Question and choices');
	await dismiss.click();
	await region.getByText('Dismissed', {exact: true}).waitFor();
	await send('Never mind, carry on.', 'BROWSER-QUESTION-DISMISSED');
	check((await stored(chat())).entries.map(entry => entry.status).join() === 'awaiting_user,dismissed,complete',
		'Question dismissal');
	await capture('workspace-question');
	const rounds = async (ids) => {
		let total = 0;
		for (const id of ids) total += (await stored(id)).entries.reduce((sum, entry) => sum + entry.rounds, 0);
		return total;
	};
	const generalRounds = await rounds([general]);
	const siteRounds = await rounds(site);
	check(generalRounds === 5 && siteRounds === 10, `Workspace rounds ${generalRounds}/${siteRounds}`);
	await openEditor(handoff, drafts['Original title']);
	check(await page.evaluate(() => wp.data.select('core/editor').getEditedPostAttribute('title')) === 'Lake Trail',
		'Editor handoff');

	// Images: generation works, refinement is refused without falling back to
	// generation, a save keeps the generated image and a discard keeps nothing.
	const mediaIds = () => page.evaluate(async () => (await wp.apiFetch({path: '/wp/v2/media?per_page=100&context=edit'})).map(item => item.id));
	const refused = async (scope) => {
		await scope.getByRole('button', {name: 'Refine Image'}).click();
		await scope.getByRole('textbox', {name: /Describe the refinements/}).fill('Make it orange');
		await scope.getByRole('button', {name: 'Refine', exact: true}).click();
		await scope.getByText('supports image refinement, not just image generation', {exact: false}).waitFor({timeout: 30000});
		await scope.getByRole('button', {name: 'Cancel Refinement'}).click();
	};
	await admin('upload.php?page=generate-image');
	const studio = page.locator('#wpbody-content');
	const media = await mediaIds();
	await studio.getByRole('textbox', {name: 'Prompt'}).fill('A heron at the edge of a lake at dawn');
	await studio.getByRole('button', {name: 'Generate', exact: true}).click();
	const save = studio.getByRole('button', {name: 'Save to Media Library'});
	await save.waitFor({timeout: 30000});
	const preview = await studio.locator('img').evaluateAll(nodes => nodes.map(node => [node.src.slice(0, 22), node.naturalWidth]));
	check(preview.some(([src, width]) => src === 'data:image/png;base64,' && width === 2), 'Generated preview');
	await refused(studio);
	await capture('image-refused');
	await save.click();
	await page.getByText('Image successfully added to the Media Library.').first().waitFor({timeout: 30000});
	const saved = await page.evaluate(async (before) => (await wp.apiFetch({path: '/wp/v2/media?per_page=100&context=edit'}))
		.filter(item => !before.includes(item.id)).map(item => ({id: item.id, mime: item.mime_type,
			width: item.media_details.width, alt: item.alt_text, generated: Number(item.meta.wpai_generated)})), media);
	check(saved.length === 1 && saved[0].mime === 'image/png' && saved[0].width === 2 && saved[0].generated === 1
		&& saved[0].alt === 'Walking the Lake Trail', 'Saved image, provenance or alt text');
	const empty = await page.evaluate(async () => (await wp.apiFetch({path: '/wp/v2/posts', method: 'POST',
		data: {title: 'Image refine draft', status: 'draft'}})).id);
	await openEditor(origin + '/wp-admin/post.php?post=' + empty + '&action=edit', empty);
	const block = await page.evaluate(() => {
		const image = wp.blocks.createBlock('core/image');
		wp.data.dispatch('core/block-editor').insertBlocks(image);
		return image.clientId;
	});
	await page.frameLocator('iframe[name="editor-canvas"]').locator('.wp-block-image')
		.getByRole('button', {name: 'Generate Image'}).click();
	const modal = page.getByRole('dialog').last();
	await modal.getByRole('textbox', {name: 'Prompt'}).fill('A wooden footbridge over a creek');
	await modal.getByRole('button', {name: 'Generate', exact: true}).click();
	await modal.getByRole('button', {name: 'Use Image'}).waitFor({timeout: 30000});
	await refused(modal);
	await modal.getByRole('button', {name: 'Close'}).click();
	const attributes = await page.evaluate((id) => wp.data.select('core/block-editor').getBlockAttributes(id), block);
	const added = (await mediaIds()).filter(id => !media.includes(id));
	check(!attributes.id && !attributes.url && added.join() === String(saved[0].id), 'A discarded image was kept');
	// Leave the draft saved and unchanged. The CLI ends run-code at any unload prompt.
	await page.evaluate((id) => wp.data.dispatch('core/block-editor').removeBlock(id), block);
	await page.evaluate(() => wp.data.dispatch('core/editor').savePost());
	await page.waitForFunction(() => !wp.data.select('core/editor').isSavingPost() && !wp.data.select('core/editor').isEditedPostDirty());

	// Every runtime call in this pass, as logged for the reviewer. run.py matches
	// these IDs against the calls browser.php intercepted.
	await admin('tools.php?page=ai-request-logs');
	await page.getByText('codex:responses/text', {exact: true}).first().waitFor();
	const kinds = {'codex:responses/workspace': 'workspace', 'codex:responses/image': 'image', 'codex:responses/text': 'text'};
	const models = {workspace: 'codex-consumer-fixture', image: 'codex-image', text: 'codex-consumer-fixture'};
	const rows = (await logRows()).filter(row => !known.has(row.id));
	const workflowIds = rows.map(row => [kinds[row.operation] || row.operation, (row.context || {}).request_id || '']);
	check(rows.every(row => row.status === 'success' && models[kinds[row.operation]] === row.model), 'Workflow Request Log rows');
	const calls = (kind) => workflowIds.filter(([name]) => name === kind).length;
	check(calls('workspace') === generalRounds + siteRounds && calls('image') === 2 && calls('text') >= 1,
		`Workflow calls ${calls('workspace')}/${calls('image')}/${calls('text')}`);
	const evidence = {source: 'browser', runtime: 'browser-fixture', model: 'codex-consumer-fixture', capEnforced: false};
	const actions = (workspaceCalls, text = 0, image = 0) => ({workspace: workspaceCalls, text, image, image_edit: 0});
	const workflows = [
		{...evidence, workflow: 'general', outcome: 'simulated_success', policy: 'model_default', actions: actions(generalRounds)},
		{...evidence, workflow: 'site', outcome: 'simulated_success', policy: 'model_default', actions: actions(siteRounds)},
		{...evidence, workflow: 'image_edit', outcome: 'expected_refusal', policy: 'verified_edit', model: 'codex-image',
			reason: 'unsupported_model', actions: actions(0, calls('text'), calls('image'))},
	];
	check(!exceptions.length, exceptions.join(', '));
	return {checked: true, enabled, web, ...result, workflows, workflow_ids: workflowIds,
		workspace: {nonce, general: generalRounds, site: siteRounds}, media: saved[0]};
}
