// The TypeScript SDK wraps codex exec. This is a separate disposable client.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Codex } from '/sdk/package/dist/index.js';

const { version } = JSON.parse(readFileSync('/sdk/package/package.json', 'utf8'));
const client = new Codex({
	codexPathOverride: '/codex/codex',
	env: process.env,
	config: {
		features: {
			apps: false, plugins: false, shell_tool: false, stable_environment_tools: false,
			view_image: false, multi_agent: false, image_generation: false,
		},
		agents: { enabled: false },
	},
});
const thread = client.startThread({
	model: process.argv[2],
	workingDirectory: '/home/fixture',
	skipGitRepoCheck: true,
	sandboxMode: 'read-only',
	approvalPolicy: 'never',
	networkAccessEnabled: false,
	webSearchMode: 'disabled',
});
const result = await thread.run([
	{ type: 'text', text: 'Respond with text only.' },
	{ type: 'local_image', path: '/home/fixture/fixture.png' },
]);
assert.equal(result.finalResponse, 'PROBE_TEXT_OK');
console.log(JSON.stringify({ version, input: 'local_image', response: result.finalResponse }));
