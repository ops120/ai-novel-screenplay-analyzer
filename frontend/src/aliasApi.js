// aliasApi.js
// Thin wrappers around the 异名同人合并 (node_aliases) endpoints.
// v29: migrated to use platformApi (httpClient) for all requests.

import { request as apiRequest } from './platformApi.js';

export async function listAliases(projectId) {
  if (!projectId) throw new Error('listAliases: projectId required');
  const data = await apiRequest(`/projects/${encodeURIComponent(projectId)}/aliases`);
  return data.aliases || [];
}

export async function createAlias(projectId, aliasLabel, mainLabel) {
  if (!projectId) throw new Error('createAlias: projectId required');
  return apiRequest(`/projects/${encodeURIComponent(projectId)}/aliases`, {
    method: 'POST',
    body: JSON.stringify({ alias_label: aliasLabel, main_label: mainLabel }),
  });
}

export async function deleteAlias(projectId, aliasId) {
  if (!projectId || !aliasId) throw new Error('deleteAlias: projectId+aliasId required');
  return apiRequest(
    `/projects/${encodeURIComponent(projectId)}/aliases/${encodeURIComponent(aliasId)}`,
    { method: 'DELETE' },
  );
}