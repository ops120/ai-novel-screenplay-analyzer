import test from 'node:test';
import assert from 'node:assert/strict';

// v28.2: continueEngineTask 合并本项目下历史失败任务（cancelled/failed/interrupted）的失败切片到 failure_indexes

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return body; },
    async text() { return JSON.stringify(body); },
  };
}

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
  const mod = await import(`./store.js?continue-action-${Date.now()}-${Math.random()}`);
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

function makeTask(id, patch) {
  return {
    id,
    projectId: 'proj-1',
    kind: 'analyze',
    status: 'interrupted',
    chunkSize: 1000,
    concurrency: 2,
    llmModelId: 'llm-1',
    systemPrompt: 'sp',
    chapterFrom: '',
    chapterTo: '',
    lastCompleted: 10,
    failedChunks: [],
    ...patch,
  };
}

test('continueEngineTask: 合并历史失败任务与自身的 failure_indexes', async () => {
  const calls = [];
  let createdBody = null;
  const fetchStub = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const u = String(url);
    calls.push({ method, url: u });
    if (method === 'POST' && u.includes('/api/projects/proj-1/tasks')) {
      createdBody = JSON.parse(opts.body);
      return jsonResponse(200, { status: 'success', taskId: 'task-2', totalChunks: 8 });
    }
    if (method === 'PATCH' && u.endsWith('/api/projects/proj-1/tasks/task-1')) {
      return jsonResponse(200, { status: 'success' });
    }
    if (method === 'GET' && u.includes('/api/projects/proj-1/tasks')) {
      return jsonResponse(200, { status: 'success', tasks: [] });
    }
    if (u.includes('/api/projects/proj-1/data')) {
      return jsonResponse(200, { status: 'success', nodes: [], edges: [] });
    }
    if (u.includes('/api/task-progress')) {
      return jsonResponse(404, { detail: 'not found' });
    }
    throw new Error(`unexpected fetch: ${method} ${u}`);
  };
  const ctx = await loadStore(fetchStub);
  try {
    ctx.mod.useStore.setState({
      projects: [{ id: 'proj-1', name: 'P1' }],
      currentProjectId: 'proj-1',
      tasks: [
        makeTask('task-1', {
          status: 'interrupted',
          lastCompleted: 10,
          failedChunks: [{ chunkIndex: 12 }],
        }),
        makeTask('task-old', {
          status: 'cancelled',
          failedChunks: [{ chunkIndex: 4 }, { chunkIndex: 7 }],
        }),
        // 其他项目的失败切片不合并
        makeTask('task-other-proj', {
          projectId: 'proj-2',
          status: 'failed',
          failedChunks: [{ chunkIndex: 99 }],
        }),
      ],
    });

    await ctx.mod.useStore.getState().continueEngineTask('task-1');

    assert.ok(createdBody, 'should have created a continue task');
    assert.equal(createdBody.kind, 'continue');
    assert.equal(createdBody.start_index, 10);
    // 自身失败 {12} + 同项目历史失败 {4,7} 合并去重
    assert.deepEqual(createdBody.failure_indexes, [4, 7, 12]);
  } finally {
    ctx.restore();
  }
});

test('continueEngineTask: completed 任务的失败切片不合并', async () => {
  const calls = [];
  let createdBody = null;
  const fetchStub = async (url, opts = {}) => {
    const method = opts.method || 'GET';
    const u = String(url);
    calls.push({ method, url: u });
    if (method === 'POST' && u.includes('/api/projects/proj-1/tasks')) {
      createdBody = JSON.parse(opts.body);
      return jsonResponse(200, { status: 'success', taskId: 'task-2', totalChunks: 5 });
    }
    if (method === 'PATCH' && u.endsWith('/api/projects/proj-1/tasks/task-1')) {
      return jsonResponse(200, { status: 'success' });
    }
    if (method === 'GET' && u.includes('/api/projects/proj-1/tasks')) {
      return jsonResponse(200, { status: 'success', tasks: [] });
    }
    if (u.includes('/api/projects/proj-1/data')) {
      return jsonResponse(200, { status: 'success', nodes: [], edges: [] });
    }
    if (u.includes('/api/task-progress')) {
      return jsonResponse(404, { detail: 'not found' });
    }
    throw new Error(`unexpected fetch: ${method} ${u}`);
  };
  const ctx = await loadStore(fetchStub);
  try {
    ctx.mod.useStore.setState({
      projects: [{ id: 'proj-1', name: 'P1' }],
      currentProjectId: 'proj-1',
      tasks: [
        makeTask('task-1', { status: 'interrupted', lastCompleted: 10, failedChunks: [] }),
        makeTask('task-old', { status: 'completed', failedChunks: [{ chunkIndex: 4 }] }),
      ],
    });

    await ctx.mod.useStore.getState().continueEngineTask('task-1');

    assert.ok(createdBody);
    assert.deepEqual(createdBody.failure_indexes, []);
  } finally {
    ctx.restore();
  }
});
