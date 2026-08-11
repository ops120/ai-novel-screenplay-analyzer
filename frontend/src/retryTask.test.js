import test from 'node:test';
import assert from 'node:assert/strict';

// v2.7: retryTaskFailedChunks 必须复用同一 task 行（POST /api/tasks/<id>/retry），
// 不再像 v2.6 那样用 apiCreateTask 创建新任务行。

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return body; },
    async text() { return JSON.stringify(body); },
  };
}

// 动态 import store.js（顶层有 localStorage/config 副作用，先搭好无页面环境）。
// 保持 fetch/alert/location/localStorage stub 直到 restore()，因为 action 在 import
// 之后才执行。
async function loadStore(fetchStub, alertStub) {
  const originalFetch = globalThis.fetch;
  const originalAlert = globalThis.alert;
  const originalLocation = globalThis.location;
  const originalLocalStorage = globalThis.localStorage;
  globalThis.fetch = fetchStub || (async () => { throw new Error('test must stub fetch'); });
  globalThis.alert = alertStub || (() => {});
  delete globalThis.location;
  globalThis.localStorage = {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
  };
  const mod = await import(`./store.js?retry-action-${Date.now()}-${Math.random()}`);
  return {
    mod,
    restore() {
      globalThis.fetch = originalFetch;
      globalThis.alert = originalAlert;
      if (originalLocation === undefined) delete globalThis.location;
      else globalThis.location = originalLocation;
      if (originalLocalStorage === undefined) delete globalThis.localStorage;
      else globalThis.localStorage = originalLocalStorage;
    },
  };
}

function defaultRoutes(calls) {
  return async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const u = String(url);
    calls.push({ method, url: u });
    if (u.endsWith('/api/tasks/task-1/retry')) {
      return jsonResponse(200, { ok: true, task_id: 'task-1', retry_targets: [3, 7] });
    }
    if (u.includes('/api/projects/proj-1/tasks')) {
      return jsonResponse(200, { status: 'success', projectId: 'proj-1', tasks: [] });
    }
    if (u.includes('/api/projects/proj-1/data')) {
      return jsonResponse(200, { status: 'success', nodes: [], edges: [] });
    }
    if (u.includes('/api/task-progress')) {
      return jsonResponse(404, { detail: 'not found' });
    }
    throw new Error(`unexpected fetch: ${method} ${u}`);
  };
}

test('retryTaskFailedChunks: 200 → 调 retryTask，不再调 createTask，刷新任务列表', async () => {
  const calls = [];
  const ctx = await loadStore(defaultRoutes(calls));
  try {
    ctx.mod.useStore.setState({
      projects: [{ id: 'proj-1', name: 'P1' }],
      currentProjectId: 'proj-1',
      tasks: [
        { id: 'task-1', projectId: 'proj-1', status: 'failed', failedChunks: [{ chunkIndex: 3 }] },
      ],
    });

    const result = await ctx.mod.useStore.getState().retryTaskFailedChunks('task-1');

    assert.deepEqual(result, { ok: true, task_id: 'task-1', retry_targets: [3, 7] });
    const retryCalls = calls.filter(c => c.method === 'POST' && c.url.endsWith('/api/tasks/task-1/retry'));
    assert.equal(retryCalls.length, 1);
    // 不得再走 createTask（POST /api/projects/.../tasks）
    const createCalls = calls.filter(c => c.method === 'POST' && c.url.includes('/api/projects/'));
    assert.equal(createCalls.length, 0);
    // refreshTasks 后 tasks 更新为后端列表（mock 返回空）
    assert.deepEqual(ctx.mod.useStore.getState().tasks, []);
  } finally {
    ctx.restore();
  }
});

test('retryTaskFailedChunks: 409 → alert 用户，不刷新', async () => {
  const calls = [];
  const alerts = [];
  const fetchStub = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const u = String(url);
    calls.push({ method, url: u });
    if (u.endsWith('/api/tasks/task-1/retry')) {
      return jsonResponse(409, { detail: 'task not in retryable state' });
    }
    throw new Error(`unexpected fetch: ${method} ${u}`);
  };
  const ctx = await loadStore(fetchStub, (m) => alerts.push(m));
  try {
    ctx.mod.useStore.setState({
      tasks: [{ id: 'task-1', projectId: 'proj-1', status: 'completed' }],
    });

    const result = await ctx.mod.useStore.getState().retryTaskFailedChunks('task-1');

    assert.equal(result, undefined);
    assert.equal(alerts.length, 1);
    assert.match(alerts[0], /续跑|409|retry/);
    assert.equal(calls.length, 1); // 只有 retry 请求，没有刷新
  } finally {
    ctx.restore();
  }
});

test('retryTaskFailedChunks: 找不到 task → 静默返回，不发任何请求', async () => {
  const calls = [];
  const ctx = await loadStore(defaultRoutes(calls));
  try {
    ctx.mod.useStore.setState({
      projects: [{ id: 'proj-1', name: 'P1' }],
      tasks: [{ id: 'task-other', projectId: 'proj-1', status: 'failed' }],
    });

    const result = await ctx.mod.useStore.getState().retryTaskFailedChunks('task-missing');

    assert.equal(result, undefined);
    assert.equal(calls.length, 0);
  } finally {
    ctx.restore();
  }
});

test('retryTaskFailedChunks: running task also allowed (v2.7b append-to-runner)', async () => {
  const calls = [];
  const ctx = await loadStore(defaultRoutes(calls));
  try {
    ctx.mod.useStore.setState({
      projects: [{ id: 'proj-1', name: 'P1' }],
      currentProjectId: 'proj-1',
      tasks: [
        { id: 'task-1', projectId: 'proj-1', status: 'running', failedChunks: [{ chunkIndex: 33 }, { chunkIndex: 38 }] },
      ],
    });

    const result = await ctx.mod.useStore.getState().retryTaskFailedChunks('task-1');

    assert.deepEqual(result, { ok: true, task_id: 'task-1', retry_targets: [3, 7] });
    const retryCalls = calls.filter(c => c.method === 'POST' && c.url.endsWith('/api/tasks/task-1/retry'));
    assert.equal(retryCalls.length, 1);
  } finally {
    ctx.restore();
  }
});