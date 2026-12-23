// AIGAMERIA Game Archive → Universal Free Token Vault (Node 18+, plain fetch).
// Configure only TOKEN_VAULT_BASE_URL and TOKEN_VAULT_PROJECT_KEY.
const baseUrl = String(process.env.TOKEN_VAULT_BASE_URL || '').replace(/\/+$/, '');
const projectKey = String(process.env.TOKEN_VAULT_PROJECT_KEY || '');
const projectId = String(process.env.TOKEN_VAULT_PROJECT_ID || 'aigameria-game-archive');

export async function askVault(input, idempotencyKey) {
  if (!baseUrl || !projectKey) throw new Error('Set TOKEN_VAULT_BASE_URL and TOKEN_VAULT_PROJECT_KEY');
  const headers = {
    authorization: `Bearer ${projectKey}`,
    'content-type': 'application/json',
  };
  if (idempotencyKey) headers['idempotency-key'] = idempotencyKey;
  const response = await fetch(`${baseUrl}/api/v1/token-vault/execute`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      project_id: projectId,
      task: 'chat',
      model_preferences: ['fast'],
      input,
      generation_parameters: { max_tokens: 256 },
    }),
  });
  return response.json();
}

if (process.argv[1] && process.argv[1].endsWith('example.mjs')) {
  const answer = await askVault('Describe one 1980s arcade game in one line.');
  if (answer.status === 'ok') console.log(answer.result.text);
  else console.log('vault error:', answer.error_code);
}
