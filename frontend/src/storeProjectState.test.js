import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const originalFetch = globalThis.fetch;
const originalConsoleError = console.error;

globalThis.localStorage = {
  getItem() { return null; },
  setItem() {},
};

const { useStore } = await import('./store.js');
const { REQUIRED_PROMPT_SAFETY_SUFFIX } = await import('./config.js');
const initialState = useStore.getState();

afterEach(() => {
  globalThis.fetch = originalFetch;
  console.error = originalConsoleError;
});

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function silenceExpectedErrors() {
  console.error = () => {};
}

function resetStore(overrides = {}) {
  useStore.setState({
    ...initialState,
    currentProjectId: null,
    nodes: [],
    edges: [],
    canonicalNodeMap: {},
    provisionalDisplayGroupMap: {},
    resolutionSummary: { pending: 0 },
    isLoadingProject: false,
    projectError: '',
    ...overrides,
  }, true);
}

test('project error is initially empty before any test reset', () => {
  assert.equal(useStore.getState().projectError, '');
});

test('project error starts empty and selecting clears stale state while pending', async () => {
  resetStore({ nodes: [{ id: 'old' }], edges: [{ id: 'old-edge' }], projectError: 'old error' });
  const request = deferred();
  silenceExpectedErrors();
  globalThis.fetch = () => request.promise;

  const selection = useStore.getState().selectProject(7);

  assert.equal(useStore.getState().currentProjectId, 7);
  assert.deepEqual(useStore.getState().nodes, []);
  assert.deepEqual(useStore.getState().edges, []);
  assert.equal(useStore.getState().isLoadingProject, true);
  assert.equal(useStore.getState().projectError, '');

  request.reject(new Error('test cleanup'));
  await selection;
});

test('successful project load keeps error empty and installs graph data', async () => {
  resetStore({ projectError: 'old error' });
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      nodes: [{ id: 'n1' }],
      edges: [{ id: 'e1' }],
      canonicalNodeMap: { raw1: 'n1' },
      provisionalDisplayGroupMap: { sameLabel1: 'display-group-1' },
      resolutionSummary: { pending: 2 },
    }),
  });

  await useStore.getState().selectProject(8);

  assert.deepEqual(useStore.getState().nodes, [{ id: 'n1' }]);
  assert.deepEqual(useStore.getState().edges, [{ id: 'e1' }]);
  assert.deepEqual(useStore.getState().canonicalNodeMap, { raw1: 'n1' });
  assert.deepEqual(useStore.getState().provisionalDisplayGroupMap, { sameLabel1: 'display-group-1' });
  assert.deepEqual(useStore.getState().resolutionSummary, { pending: 2 });
  assert.equal(useStore.getState().isLoadingProject, false);
  assert.equal(useStore.getState().projectError, '');
});

test('resolution pending count has one project-scoped store source of truth', () => {
  resetStore({ currentProjectId: 'p1', resolutionSummary: { pending: 2, completed: 7 } });
  assert.equal(typeof useStore.getState().setResolutionPendingCount, 'function');

  useStore.getState().setResolutionPendingCount('p1', 5);
  assert.deepEqual(useStore.getState().resolutionSummary, { pending: 5, completed: 7 });

  useStore.getState().setResolutionPendingCount('different-project', 99);
  assert.deepEqual(useStore.getState().resolutionSummary, { pending: 5, completed: 7 });
});

test('setSystemPrompt keeps custom text but installs the required safety contract immediately', () => {
  resetStore({ systemPrompt: '' });

  useStore.getState().setSystemPrompt('我的自定义抽取规则。');

  assert.equal(useStore.getState().systemPrompt.startsWith('我的自定义抽取规则。'), true);
  assert.equal(useStore.getState().systemPrompt.endsWith(REQUIRED_PROMPT_SAFETY_SUFFIX), true);
});

test('refreshCurrentProjectData preserves workspace state and remaps the selected raw node', async () => {
  resetStore({
    currentProjectId: 'book/1',
    nodes: [{ id: 'xuanjizi' }, { id: 'luweiying' }],
    edges: [{ id: 'old-edge' }],
    selectedNodeId: 'xuanjizi',
    graphRange: { from: 12, to: 18 },
    graphScope: 'custom',
    viewMode: 'multi',
    pastedText: '原文仍应保留',
    textMeta: { source: 'paste', chars: 6 },
  });
  let requestedUrl = '';
  globalThis.fetch = async (url) => {
    requestedUrl = url;
    return {
      ok: true,
      json: async () => ({
        nodes: [{ id: 'luweiying', label: '鲁卫英', aliases: ['璇玑子'] }],
        edges: [],
        canonicalNodeMap: { xuanjizi: 'luweiying', luweiying: 'luweiying' },
        resolutionSummary: { pending: 1 },
      }),
    };
  };

  await useStore.getState().refreshCurrentProjectData();

  const state = useStore.getState();
  assert.equal(requestedUrl, '/api/projects/book%2F1/data');
  assert.deepEqual(state.nodes.map((node) => node.id), ['luweiying']);
  assert.equal(state.selectedNodeId, 'luweiying');
  assert.deepEqual(state.canonicalNodeMap, {
    xuanjizi: 'luweiying',
    luweiying: 'luweiying',
  });
  assert.deepEqual(state.resolutionSummary, { pending: 1 });
  assert.deepEqual(state.graphRange, { from: 12, to: 18 });
  assert.equal(state.graphScope, 'custom');
  assert.equal(state.viewMode, 'multi');
  assert.equal(state.pastedText, '原文仍应保留');
  assert.deepEqual(state.textMeta, { source: 'paste', chars: 6 });
});

test('refreshCurrentProjectData clears a selection missing from both map and resolved nodes', async () => {
  resetStore({ currentProjectId: 'p1', selectedNodeId: 'removed' });
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      nodes: [{ id: 'remaining' }],
      edges: [],
      canonicalNodeMap: {},
      resolutionSummary: { pending: 0 },
    }),
  });

  await useStore.getState().refreshCurrentProjectData();

  assert.equal(useStore.getState().selectedNodeId, null);
});

test('refreshCurrentProjectData preserves a newer user selection made while the request is pending', async () => {
  resetStore({
    currentProjectId: 'p1',
    nodes: [{ id: 'a' }, { id: 'b' }],
    selectedNodeId: 'a',
  });
  const request = deferred();
  globalThis.fetch = () => request.promise;

  const refresh = useStore.getState().refreshCurrentProjectData();
  useStore.setState({ selectedNodeId: 'b' });
  request.resolve({
    ok: true,
    json: async () => ({
      nodes: [{ id: 'a' }, { id: 'b' }],
      edges: [],
      canonicalNodeMap: {},
      resolutionSummary: { pending: 0 },
    }),
  });
  await refresh;

  assert.equal(useStore.getState().selectedNodeId, 'b');
});

test('provisional display grouping never remaps the selected raw node as a confirmed identity', async () => {
  resetStore({ currentProjectId: 'p1', selectedNodeId: 'same-label-2' });
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      nodes: [
        { id: 'same-label-1', label: '同名人物', identityStatus: 'provisional' },
        { id: 'same-label-2', label: '同名人物', identityStatus: 'provisional' },
      ],
      edges: [],
      canonicalNodeMap: {},
      provisionalDisplayGroupMap: {
        'same-label-1': 'same-label-1',
        'same-label-2': 'same-label-1',
      },
      resolutionSummary: { pending: 1 },
    }),
  });

  await useStore.getState().refreshCurrentProjectData();

  const state = useStore.getState();
  assert.equal(state.selectedNodeId, 'same-label-2');
  assert.deepEqual(state.canonicalNodeMap, {});
  assert.equal(state.provisionalDisplayGroupMap['same-label-2'], 'same-label-1');
});

test('a late graph refresh cannot overwrite a newly selected project', async () => {
  resetStore({
    currentProjectId: 'old-project',
    nodes: [{ id: 'old' }],
    edges: [{ id: 'old-edge' }],
  });
  const request = deferred();
  globalThis.fetch = () => request.promise;

  const refresh = useStore.getState().refreshCurrentProjectData();
  useStore.setState({
    currentProjectId: 'new-project',
    nodes: [{ id: 'new' }],
    edges: [{ id: 'new-edge' }],
    canonicalNodeMap: { new: 'new' },
  });
  request.resolve({
    ok: true,
    json: async () => ({
      nodes: [{ id: 'late' }],
      edges: [{ id: 'late-edge' }],
      canonicalNodeMap: { late: 'late' },
      resolutionSummary: { pending: 99 },
    }),
  });
  await refresh;

  const state = useStore.getState();
  assert.equal(state.currentProjectId, 'new-project');
  assert.deepEqual(state.nodes, [{ id: 'new' }]);
  assert.deepEqual(state.edges, [{ id: 'new-edge' }]);
  assert.deepEqual(state.canonicalNodeMap, { new: 'new' });
});

test('rejected project load exposes a readable error instead of ordinary empty state', async () => {
  resetStore();
  silenceExpectedErrors();
  globalThis.fetch = async () => { throw new Error('network unavailable'); };

  await useStore.getState().selectProject(9);

  assert.deepEqual(useStore.getState().nodes, []);
  assert.deepEqual(useStore.getState().edges, []);
  assert.equal(useStore.getState().isLoadingProject, false);
  assert.match(useStore.getState().projectError, /network unavailable/i);
});

test('non-2xx project load is treated as an error even when JSON is valid', async () => {
  resetStore();
  silenceExpectedErrors();
  globalThis.fetch = async () => ({
    ok: false,
    status: 503,
    statusText: 'Service Unavailable',
    json: async () => ({ nodes: [{ id: 'must-not-appear' }], edges: [] }),
  });

  await useStore.getState().selectProject(10);

  assert.deepEqual(useStore.getState().nodes, []);
  assert.deepEqual(useStore.getState().edges, []);
  assert.equal(useStore.getState().isLoadingProject, false);
  assert.match(useStore.getState().projectError, /503|service unavailable/i);
});

test('invalid JSON project response becomes a readable load error', async () => {
  resetStore();
  silenceExpectedErrors();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => { throw new SyntaxError('Unexpected token'); },
  });

  await useStore.getState().selectProject(11);

  assert.equal(useStore.getState().isLoadingProject, false);
  assert.match(useStore.getState().projectError, /unexpected token/i);
});

test('deleting the current project clears its load error', async () => {
  resetStore({ currentProjectId: 12, projectError: 'load failed' });
  globalThis.fetch = async (url) => url.endsWith('/projects/12')
    ? { ok: true }
    : { ok: true, json: async () => [] };

  await useStore.getState().deleteProject(12);

  assert.equal(useStore.getState().currentProjectId, null);
  assert.equal(useStore.getState().projectError, '');
});

test('creating a project clears a stale load error and automatically selects it', async () => {
  resetStore({ projectError: 'old load error' });
  const projectData = deferred();
  globalThis.fetch = async (url, options = {}) => {
    if (url.endsWith('/projects') && options.method === 'POST') {
      return { ok: true, json: async () => ({ id: 13 }) };
    }
    if (url.endsWith('/projects')) {
      return { ok: true, json: async () => [{ id: 13, name: 'New project' }] };
    }
    if (url.endsWith('/projects/13/data')) {
      return projectData.promise;
    }
    // v26.3-fix: selectProject now also fetches /failure (backend failureStore). Return 404 so getFailure resolves to null.
    if (url.includes('/projects/') && url.endsWith('/failure')) {
      return { ok: false, status: 404, json: async () => ({}) };
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  let completed = false;
  const creation = useStore.getState().createProject('New project').then(() => { completed = true; });
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(completed, false);

  projectData.resolve({ ok: true, json: async () => ({ nodes: [], edges: [] }) });
  await creation;

  assert.equal(useStore.getState().projectError, '');
  assert.equal(useStore.getState().currentProjectId, 13);
  assert.equal(useStore.getState().isLoadingProject, false);
});

test('createProject rejects non-2xx responses and never selects an undefined project', async () => {
  resetStore({ projectError: 'old load error' });
  silenceExpectedErrors();
  globalThis.fetch = async () => ({ ok: false, status: 422, statusText: 'Unprocessable Entity' });

  await assert.rejects(
    useStore.getState().createProject('Broken project'),
    /422|unprocessable entity/i,
  );

  assert.equal(useStore.getState().currentProjectId, null);
});

test('a late successful selection cannot overwrite the newer project state', async () => {
  resetStore();
  const requestA = deferred();
  const requestB = deferred();
  globalThis.fetch = url => url.endsWith('/projects/21/data') ? requestA.promise : requestB.promise;

  const selectionA = useStore.getState().selectProject(21);
  const selectionB = useStore.getState().selectProject(22);
  requestB.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'B' }], edges: [] }) });
  await selectionB;
  requestA.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'A' }], edges: [] }) });
  await selectionA;

  assert.equal(useStore.getState().currentProjectId, 22);
  assert.deepEqual(useStore.getState().nodes, [{ id: 'B' }]);
  assert.equal(useStore.getState().projectError, '');
  assert.equal(useStore.getState().isLoadingProject, false);
});

test('a late same-project selection cannot overwrite a newer request for that project', async () => {
  resetStore();
  const requestA = deferred();
  const requestB = deferred();
  let callCount = 0;
  globalThis.fetch = () => (++callCount === 1 ? requestA.promise : requestB.promise);

  const selectionA = useStore.getState().selectProject(31);
  const selectionB = useStore.getState().selectProject(31);
  requestB.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'newer' }], edges: [] }) });
  await selectionB;
  requestA.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'older' }], edges: [] }) });
  await selectionA;

  assert.deepEqual(useStore.getState().nodes, [{ id: 'newer' }]);
});

test('a late failed selection cannot overwrite the newer project state', async () => {
  resetStore();
  const requestA = deferred();
  const requestB = deferred();
  silenceExpectedErrors();
  globalThis.fetch = url => url.endsWith('/projects/23/data') ? requestA.promise : requestB.promise;

  const selectionA = useStore.getState().selectProject(23);
  const selectionB = useStore.getState().selectProject(24);
  requestB.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'B' }], edges: [] }) });
  await selectionB;
  requestA.reject(new Error('late A failure'));
  await selectionA;

  assert.equal(useStore.getState().currentProjectId, 24);
  assert.deepEqual(useStore.getState().nodes, [{ id: 'B' }]);
  assert.equal(useStore.getState().projectError, '');
  assert.equal(useStore.getState().isLoadingProject, false);
});

test('deleting the current project invalidates its in-flight load', async () => {
  resetStore();
  const projectData = deferred();
  globalThis.fetch = async (url, options = {}) => {
    if (url.endsWith('/projects/25/data')) return projectData.promise;
    if (url.endsWith('/projects/25') && options.method === 'DELETE') return { ok: true };
    if (url.endsWith('/projects')) return { ok: true, json: async () => [] };
    throw new Error(`Unexpected fetch: ${url}`);
  };

  const selection = useStore.getState().selectProject(25);
  await useStore.getState().deleteProject(25);
  projectData.resolve({ ok: true, json: async () => ({ nodes: [{ id: 'late' }], edges: [] }) });
  await selection;

  assert.equal(useStore.getState().currentProjectId, null);
  assert.deepEqual(useStore.getState().nodes, []);
  assert.equal(useStore.getState().projectError, '');
  assert.equal(useStore.getState().isLoadingProject, false);
});

// v26：项目简介落库端到端（store.updateProjectDescription）
test('updateProjectDescription sends PUT with empty name + new description, refreshes projects', async () => {
  resetStore();
  let putBody = null;
  const fetched = [];
  globalThis.fetch = async (url, options = {}) => {
    fetched.push({ url, options });
    if (url.endsWith('/projects/99') && options.method === 'PUT') {
      putBody = JSON.parse(options.body);
      return { ok: true, json: async () => ({ status: 'success' }) };
    }
    if (url.endsWith('/projects')) {
      return { ok: true, json: async () => [{ id: 99, name: '原名', description: '新简介' }] };
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  const result = await useStore.getState().updateProjectDescription(99, '新简介');
  assert.equal(result.ok, true);
  assert.deepEqual(putBody, { name: '', description: '新简介' });
  // 验证 projects 被刷新
  const proj = useStore.getState().projects.find((p) => p.id === 99);
  assert.equal(proj.description, '新简介');
});

test('updateProjectDescription rejects non-2xx responses and surfaces the error', async () => {
  resetStore();
  silenceExpectedErrors();
  globalThis.fetch = async () => ({ ok: false, status: 500, statusText: 'Server Error' });

  await assert.rejects(
    useStore.getState().updateProjectDescription(100, 'X'),
    /500|server error/i,
  );
});
