// v25-fix：炼化进度持久化改为本地后端 SQLite 持久化。
//
// 历史：
//   v20-v24 用浏览器 localStorage，整篇原文 base64 写入；5MB 配额对百万字长卷是
//   致命瓶颈（999 项目 15MB 文本写不进去，刷新后整页空空如也）。
//
// 这次改造：
//   - 全部走 platformApi（httpClient），无 localStorage 依赖。
//   - saveProgress 走 PUT（专用 64MB 通道）一次写完整篇原文 + 切片参数。
//   - updateProgress 走 PATCH 只更新 lastCompleted（不再重传原文，断点节省带宽）。
//   - getProgress 走 GET 单条（含 text）；listProgress 走 GET 列表（不含 text，
//     避免一次拉几 MB → 几十 MB 进内存）。
//   - clearProgress 走 DELETE（完成/放弃时调用）。
//
// v29: migrated to use platformApi (httpClient) for all requests.

import { request as apiRequest } from './platformApi.js';

function endpointPath(projectId) {
  const pid = encodeURIComponent(String(projectId ?? ''));
  return `/task-progress/${pid}`;
}

/**
 * 落盘或更新炼化进度（首次写、每次切片进度更新都走它）。
 *
 * 注意：taskManager.executeTask 启动时必须 await 此调用成功，
 * 否则刷新就丢断点。
 *
 * @param {string} projectId
 * @param {object} payload
 * @returns {Promise<object>} 后端响应（含 status: 'success'）
 */
export async function saveProgress(projectId, payload) {
  if (!projectId) throw new Error('saveProgress: projectId 必填');
  const body = {
    active: true,
    timestamp: Date.now(),
    totalChunks: payload.totalChunks,
    lastCompleted: payload.lastCompleted || 0,
    text: payload.text || '',
    chunkSize: payload.chunkSize,
    concurrency: payload.concurrency,
    llmModelName: payload.llmModelName || '',
    chapterFrom: payload.chapterFrom || '',
    chapterTo: payload.chapterTo || '',
  };
  return apiRequest(endpointPath(projectId), {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

/**
 * 单条断点详情（含原文）。仅在「点击继续」时调用，避免列表阶段拉大文本。
 * @returns {Promise<object|null>} 不存在时返 null
 */
export async function getProgress(projectId) {
  if (!projectId) return null;
  try {
    return await apiRequest(endpointPath(projectId));
  } catch (e) {
    if (e && e.status === 404) return null;
    throw e;
  }
}

/**
 * 全部 active 断点列表（不含 text）。刷新初始化用。
 * @returns {Promise<Array>}
 */
export async function listProgress() {
  return apiRequest('/task-progress');
}

/**
 * 增量更新 lastCompleted（不重传原文，单调不回退由后端 MAX 保证）。
 *
 * @param {string} projectId
 * @param {{ lastCompleted: number }} patch
 * @param {AbortSignal} [signal] 外部取消信号。
 */
// v26.1：PATCH 节流 —— 简单去重：相同 lastCompleted 跳过 fetch。
const _lastPatched = new Map();

export async function updateProgress(projectId, patch, signal) {
  if (!projectId) throw new Error('updateProgress: projectId 必填');
  if (!patch || typeof patch.lastCompleted !== 'number') {
    throw new Error('updateProgress: payload.lastCompleted 必填');
  }
  const last = _lastPatched.get(projectId);
  if (last !== undefined && last === patch.lastCompleted) {
    return { status: 'success', projectId, throttled: true };
  }
  const opts = {
    method: 'PATCH',
    body: JSON.stringify({ lastCompleted: patch.lastCompleted }),
  };
  if (signal) opts.signal = signal;
  const out = await apiRequest(endpointPath(projectId), opts);
  _lastPatched.set(projectId, patch.lastCompleted);
  return out;
}

/**
 * 删除某项目的断点（任务完成或用户放弃时调用）。
 */
export async function clearProgress(projectId) {
  if (!projectId) return;
  _lastPatched.delete(projectId);
  try {
    return await apiRequest(endpointPath(projectId), { method: 'DELETE' });
  } catch (e) {
    if (e && e.status === 404) return { status: 'success', projectId };
    throw e;
  }
}