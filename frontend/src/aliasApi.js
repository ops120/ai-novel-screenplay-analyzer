// aliasApi.js
// Thin wrappers around the 异名同人合并 (node_aliases) endpoints.

import { API_BASE } from './config.js';

async function _jsonOrThrow(res) {
  const text = await res.text();
  let body = {};
  try { body = text ? JSON.parse(text) : {}; } catch { body = { raw: text }; }
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : body;
    const err = new Error(detail?.message || `HTTP ${res.status}`);
    err.status = res.status;
    err.body = body;
    err.errorCode = detail?.error || '';
    throw err;
  }
  return body;
}

export async function listAliases(projectId) {
  if (!projectId) throw new Error('listAliases: projectId required');
  const res = await fetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/aliases`);
  const data = await _jsonOrThrow(res);
  return data.aliases || [];
}

export async function createAlias(projectId, aliasLabel, mainLabel) {
  if (!projectId) throw new Error('createAlias: projectId required');
  const res = await fetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/aliases`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ alias_label: aliasLabel, main_label: mainLabel }),
  });
  return _jsonOrThrow(res);
}

export async function deleteAlias(projectId, aliasId) {
  if (!projectId || !aliasId) throw new Error('deleteAlias: projectId+aliasId required');
  const res = await fetch(
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/aliases/${encodeURIComponent(aliasId)}`,
    { method: 'DELETE' },
  );
  return _jsonOrThrow(res);
}