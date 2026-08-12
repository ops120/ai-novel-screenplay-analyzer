// v26.3：失败切片记录持久化迁移到后端 SQLite。
//
// 历史：v18-v26.2 用浏览器 localStorage（5MB 配额对长篇不够），
// key='storymap_analyze_failures', TTL 7 天。
//
// 现在：
//   - 全部走 platformApi（httpClient），无 localStorage 依赖。
//   - saveFailure 走 PUT（upsert），getFailure 走 GET，clearFailure 走 DELETE（幂等）。
//   - 返回值统一 Promise；HTTP 错误抛错让调用方知晓。
//   - listFailures 不再提供（历史仅测试用，无调用方）。
//
// v29: migrated to use platformApi (httpClient) for all requests.

import { request as apiRequest } from './platformApi.js';

function endpointPath(projectId) {
  const pid = encodeURIComponent(String(projectId ?? ''));
  return `/projects/${pid}/failure`;
}

/**
 * 保存失败切片记录（upsert）。
 * @param {string} projectId
 * @param {object} payload
 * @returns {Promise<object>} 后端响应
 */
export async function saveFailure(projectId, payload) {
  if (!projectId) throw new Error('saveFailure: projectId 必填');
  const body = {
    chunkSize: payload.chunkSize || 0,
    totalChunks: payload.totalChunks || 0,
    chunks: Array.isArray(payload.chunks) ? payload.chunks : [],
    chapterFrom: payload.chapterFrom || '',
    chapterTo: payload.chapterTo || '',
  };
  return apiRequest(endpointPath(projectId), {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

/**
 * 读失败记录。无记录时返回 null。
 * @returns {Promise<object|null>}
 */
export async function getFailure(projectId) {
  if (!projectId) return null;
  try {
    return await apiRequest(endpointPath(projectId));
  } catch (e) {
    if (e && e.status === 404) return null;
    throw e;
  }
}

/**
 * 清空失败记录。幂等——无记录也返回成功。
 * 不存在项目 → 404 抛错（与后端契约一致）。
 */
export async function clearFailure(projectId) {
  if (!projectId) return;
  try {
    return await apiRequest(endpointPath(projectId), { method: 'DELETE' });
  } catch (e) {
    if (e && e.status === 404) {
      return { status: 'success', projectId, deleted: true };
    }
    throw e;
  }
}