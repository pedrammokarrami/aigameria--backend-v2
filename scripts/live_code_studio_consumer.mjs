// Runs the real Code Studio integration (server/agents/llm.js complete())
// against a live AIGAMERIA Universal Free Token Vault.
//
// Environment: CODE_STUDIO_DIR, TOKEN_VAULT_BASE_URL, TOKEN_VAULT_PROJECT_KEY,
// TOKEN_VAULT_PROJECT_ID. The caller passes a clean environment with no
// provider key at all, so a successful answer proves the consumer needed only
// the Vault base URL and its own project credential.
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const codeStudioDir = process.env.CODE_STUDIO_DIR;
if (!codeStudioDir) {
  console.log(JSON.stringify({ ok: false, error: 'CODE_STUDIO_DIR is not set' }));
  process.exit(2);
}

let complete;
try {
  const target = path.resolve(codeStudioDir, 'server', 'agents', 'llm.js');
  ({ complete } = await import(pathToFileURL(target).href));
} catch (error) {
  console.log(JSON.stringify({ ok: false, error: `import failed: ${String(error && error.message || error).slice(0, 190)}` }));
  process.exit(2);
}

try {
  const answer = await complete({
    provider: { baseUrl: '', model: '', apiKey: '' },
    system: 'You are a concise assistant.',
    user: process.env.VAULT_PROMPT || 'Reply with the single word: ok',
    maxTokens: Number(process.env.VAULT_MAX_TOKENS || '128'),
  });
  const text = typeof answer.text === 'string' ? answer.text : '';
  console.log(JSON.stringify({
    ok: true,
    text_chars: text.length,
    text_excerpt: text.slice(0, 80),
    usage: answer.usage || null,
    request_id: answer.requestId || null,
  }));
  process.exit(0);
} catch (error) {
  console.log(JSON.stringify({
    ok: false,
    error: String(error && error.message || error).slice(0, 200),
    retryable: Boolean(error && error.retryable),
  }));
  process.exit(1);
}
