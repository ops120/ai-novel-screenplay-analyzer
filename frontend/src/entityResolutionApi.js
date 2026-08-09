import { API_BASE } from './config.js';

async function jsonOrThrow(response) {
  const text = await response.text();
  let body = {};
  try {
    body = text ? JSON.parse(text) : {};
  } catch {
    body = { raw: text };
  }

  if (!response.ok) {
    const detail = body?.detail || body;
    const error = new Error(detail?.message || `HTTP ${response.status}`);
    error.status = response.status;
    error.body = body;
    error.errorCode = detail?.error || detail?.code || '';
    throw error;
  }
  return body;
}

function projectPath(projectId) {
  if (!projectId) throw new Error('entity resolutions: projectId required');
  return `${API_BASE}/projects/${encodeURIComponent(projectId)}/entity-resolutions`;
}

export async function listEntityResolutions(projectId, status = 'pending') {
  const query = new URLSearchParams({ status });
  const response = await fetch(`${projectPath(projectId)}?${query.toString()}`);
  return jsonOrThrow(response);
}

export async function scanEntityResolutions(projectId) {
  const response = await fetch(`${projectPath(projectId)}/scan`, { method: 'POST' });
  return jsonOrThrow(response);
}

export async function decideEntityResolution(projectId, resolutionId, payload) {
  if (!resolutionId) throw new Error('entity resolutions: resolutionId required');
  const response = await fetch(
    `${projectPath(projectId)}/${encodeURIComponent(resolutionId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    },
  );
  return jsonOrThrow(response);
}

export async function undoEntityResolution(projectId, resolutionId, payload) {
  if (!resolutionId) throw new Error('entity resolutions: resolutionId required');
  const response = await fetch(
    `${projectPath(projectId)}/${encodeURIComponent(resolutionId)}/undo`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    },
  );
  return jsonOrThrow(response);
}
