// taskApi.js
// Thin wrappers around the backend task engine endpoints.
// v28: backend task engine replaces in-browser execution; the frontend only
// creates/polls/patches/deletes tasks here.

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

export async function listTasks(projectId) {
  if (!projectId) throw new Error('listTasks: projectId required');
  const res = await fetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/tasks`);
  return _jsonOrThrow(res);
}

export async function createTask(projectId, payload) {
  if (!projectId) throw new Error('createTask: projectId required');
  const res = await fetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  });
  return _jsonOrThrow(res);
}

export async function patchTask(projectId, taskId, payload) {
  if (!projectId || !taskId) throw new Error('patchTask: projectId+taskId required');
  const res = await fetch(
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    },
  );
  return _jsonOrThrow(res);
}

export async function deleteTask(projectId, taskId) {
  if (!projectId || !taskId) throw new Error('deleteTask: projectId+taskId required');
  const res = await fetch(
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}`,
    { method: 'DELETE' },
  );
  return _jsonOrThrow(res);
}

// v2.7: retry reuses the same task row — no new task is created.
// API_BASE already includes the /api prefix, so the path is tasks/<id>/retry.
export async function retryTask(taskId) {
  const r = await fetch(`${API_BASE}/tasks/${taskId}/retry`, { method: 'POST' });
  if (!r.ok) {
    const text = await r.text().catch(() => '');
    const err = new Error(`retry failed: ${r.status} ${text}`);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

// Map a backend task row to the shape the rest of the UI expects.
export function rowToTask(row) {
  if (!row) return null;
  const status = row.status || 'idle';
  const total = Number(row.totalChunks || row.total || 0);
  const completed = Number(row.completed || 0);
  const successCount = Number(row.successCount || 0);
  const failedCount = Number(row.failedCount || 0);
  const concurrency = Number(row.concurrency || 0);
  const chunkSize = Number(row.chunkSize || 0);
  const lastCompleted = Number(row.lastCompleted || 0);
  const createdAtMs = row.createdAt ? Date.parse(row.createdAt) || Date.now() : Date.now();
  const updatedAtMs = row.updatedAt ? Date.parse(row.updatedAt) || Date.now() : Date.now();
  const progress = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;
  let failedChunks = [];
  if (Array.isArray(row.failedIndexes)) {
    // v28: backend now stores per-chunk {chunkIndex, message, status} dicts.
    // Older rows (pre-v28) may still hold plain chunk indices; treat those as
    // legacy records with empty message/status so the UI shows "未知错误"
    // instead of crashing.
    failedChunks = row.failedIndexes.map((item, i) => {
      if (item && typeof item === 'object' && Number.isFinite(item.chunkIndex)) {
        return {
          chunkIndex: item.chunkIndex,
          message: typeof item.message === 'string' ? item.message : '',
          status: Number.isFinite(item.status) ? item.status : (item.status ?? ''),
          _order: i,
        };
      }
      return { chunkIndex: Number(item), message: '', status: '', _order: i };
    });
  }
  let parsedChapter = { from: row.chapterFrom || '', to: row.chapterTo || '' };
  return {
    id: row.taskId || row.id,
    kind: row.kind || 'analyze',
    projectId: row.projectId,
    projectName: row.projectName || '',
    modelName: row.modelName || '',
    llmModelId: row.llmModelId || row.llm_model_id || '',
    status,
    total,
    overallTotal: total,
    completed,
    successCount,
    failedCount,
    rateLimitCount: Number(row.rateLimitCount || 0),
    degraded: !!row.degraded,
    initialConcurrency: concurrency,
    currentConcurrency: concurrency,
    concurrency,
    chapterFrom: parsedChapter.from,
    chapterTo: parsedChapter.to,
    createdAt: createdAtMs,
    startedAt: row.startedAt ? Date.parse(row.startedAt) || 0 : 0,
    finishedAt: row.finishedAt ? Date.parse(row.finishedAt) || 0 : 0,
    updatedAt: updatedAtMs,
    errorMessage: row.error || '',
    systemPrompt: row.systemPrompt || row.system_prompt || '',
    failedChunks,
    chunks: [],
    chunkMetas: [],
    startIndex: lastCompleted,
    progress,
    isPaused: status === 'paused',
    chunkSize,
    lastCompleted,
  };
}
