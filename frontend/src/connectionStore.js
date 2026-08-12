// connectionStore.js
// Zustand store for connection state, platform token, and platform status.
//
// Manages:
// - Connection status (connected / disconnected / error)
// - Platform token (external only; browser uses HttpOnly cookies)
// - Platform status from /api/v1/capabilities (or /api/capabilities)
// - Auto-reconnect logic

import { create } from 'zustand';
import { request } from './platformApi.js';
import { init as initHttpClient, setToken } from './httpClient.js';

export const useConnectionStore = create((set, get) => ({
  // Connection state
  status: 'disconnected',  // 'connected' | 'disconnected' | 'error'
  error: '',

  // Platform status (from capabilities endpoint)
  platformStatus: null,    // { apiVersion, schemaVersion, ready, workers, scope, deprecationNotice }

  // Token management (external only; browser uses HttpOnly cookie)
  token: null,
  hasToken: false,

  /**
   * Connect with an optional external token.
   * For browser environments, relies on HttpOnly cookies (no token needed).
   * For external environments (CLI, tests), pass a bearer token.
   */
  connect: async (token) => {
    const isBrowser = typeof window !== 'undefined';

    if (token) {
      // External token: store in memory only (never in localStorage)
      set({ token, hasToken: true });
      setToken(() => token);
      if (!isBrowser) {
        initHttpClient({ token: () => token });
      }
    }

    try {
      const caps = await request('/capabilities', { timeout: 5000 });
      set({
        status: 'connected',
        error: '',
        platformStatus: {
          apiVersion: caps.apiVersion || caps.api_version || '',
          schemaVersion: caps.schemaVersion || caps.schema_version || '',
          ready: caps.ready !== false,
          workers: caps.workers ?? caps.workerCount ?? caps.worker_count ?? 0,
          scope: caps.scope || '',
          deprecationNotice: caps.deprecationNotice || caps.deprecation_notice || '',
        },
      });
    } catch (e) {
      set({
        status: 'error',
        error: e?.message || 'Connection failed',
      });
      throw e;
    }
  },

  /** Disconnect and clear token. */
  disconnect: () => {
    set({
      status: 'disconnected',
      error: '',
      platformStatus: null,
      token: null,
      hasToken: false,
    });
    setToken(null);
  },

  /** Refresh platform status from capabilities endpoint. */
  refreshStatus: async () => {
    try {
      const caps = await request('/capabilities', { timeout: 5000 });
      set({
        status: 'connected',
        error: '',
        platformStatus: {
          apiVersion: caps.apiVersion || caps.api_version || '',
          schemaVersion: caps.schemaVersion || caps.schema_version || '',
          ready: caps.ready !== false,
          workers: caps.workers ?? caps.workerCount ?? caps.worker_count ?? 0,
          scope: caps.scope || '',
          deprecationNotice: caps.deprecationNotice || caps.deprecation_notice || '',
        },
      });
    } catch (e) {
      set({ error: e?.message || 'Status refresh failed' });
    }
  },
}));

export default useConnectionStore;
