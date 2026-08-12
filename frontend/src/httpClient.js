// httpClient.js
// Unified HTTP client for all frontend API calls.
//
// Responsibilities:
// - Resolve base URL from env (VITE_API_BASE) or same-origin /api
// - Inject auth: Bearer token (external) or SameSite cookie (browser)
// - Generate unique request IDs (X-Request-Id)
// - Parse errors uniformly (status, body, errorCode)
// - AbortController support (pass signal in opts)
// - 401: emit pairing prompt event
// - 429: honor Retry-After header
// - No console.log of tokens or secrets

import { resolveApiBase } from './apiBase.js';

let _base = null;
let _tokenGetter = null;
let _onPair = null;

/**
 * Initialize the HTTP client. Safe to call multiple times.
 * @param {object} opts
 * @param {string} [opts.base]        Override base URL
 * @param {string} [opts.envBase]     VITE_API_BASE value
 * @param {Function} [opts.token]     () => string | null — bearer token getter
 * @param {Function} [opts.onPair]    (payload) => void — called on 401
 */
export function init(opts = {}) {
  if (opts.base != null) _base = opts.base;
  else if (opts.envBase || !_base) _base = resolveApiBase({ envBase: opts.envBase });
  if (opts.token !== undefined) _tokenGetter = opts.token;
  if (opts.onPair !== undefined) _onPair = opts.onPair;
}

/** Get the current base URL (lazy-init with defaults). */
export function getBase() {
  if (!_base) init();
  return _base;
}

/** Set or clear the bearer token getter. */
export function setToken(getter) {
  _tokenGetter = typeof getter === 'function' ? getter : null;
}

/** Set or clear the 401 pairing callback. */
export function setOnPair(fn) {
  _onPair = typeof fn === 'function' ? fn : null;
}

let _reqSeq = 0;
function nextRequestId() {
  _reqSeq += 1;
  return `fe-${Date.now().toString(36)}-${_reqSeq}`;
}

/**
 * Core request function.
 *
 * @param {string} path       Path relative to base (e.g. "/projects/p1/tasks")
 * @param {object} [opts]     Fetch options + { parseText, timeout }
 * @param {string} [opts.parseText]  'json' (default) | 'text' | 'none'
 * @param {number} [opts.timeout]    Abort timeout in ms (0 = no timeout)
 * @returns {Promise<any>}    Parsed response body
 */
export async function request(path, opts = {}) {
  const base = getBase();
  const url = path.startsWith('http') ? path : `${base}${path}`;
  const requestId = nextRequestId();

  const { parseText, timeout, ...fetchOpts } = opts;
  const headers = new Headers(fetchOpts.headers);

  if (!headers.has('Accept')) headers.set('Accept', 'application/json');

  if (fetchOpts.body != null && !headers.has('Content-Type')) {
    if (typeof fetchOpts.body === 'string') {
      headers.set('Content-Type', 'application/json');
    }
  }

  headers.set('X-Request-Id', requestId);

  // Auth: external token takes priority over browser cookie
  const isBrowser = typeof window !== 'undefined';
  if (!isBrowser && _tokenGetter) {
    const tok = _tokenGetter();
    if (tok && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${tok}`);
    }
  }

  let controller = null;
  let timer = null;
  if (timeout > 0 && !fetchOpts.signal) {
    controller = new AbortController();
    timer = setTimeout(() => controller.abort(), timeout);
    fetchOpts.signal = controller.signal;
  }

  try {
    const res = await fetch(url, { ...fetchOpts, headers, credentials: isBrowser ? 'same-origin' : fetchOpts.credentials });

    // 401: emit pairing prompt
    if (res.status === 401) {
      if (_onPair) {
        try { _onPair({ requestId, url }); } catch { /* swallow */ }
      }
      throw new Error('Authentication required (401)');
    }

    // 429: honor Retry-After
    if (res.status === 429) {
      const retryAfter = parseInt(res.headers.get('Retry-After'), 10);
      if (retryAfter > 0) {
        await new Promise(r => setTimeout(r, retryAfter * 1000));
      }
      throw new Error('Rate limited (429)');
    }

    // Error: parse body and throw
    if (!res.ok) {
      let body = null;
      try { body = await res.json(); } catch { body = null; }
      const detail = body?.detail || body;
      const err = new Error(detail?.message || `HTTP ${res.status}`);
      err.status = res.status;
      err.body = body;
      err.errorCode = detail?.error || '';
      throw err;
    }

    // Success: parse response
    const mode = parseText || 'json';
    if (mode === 'none') return undefined;
    if (mode === 'text') return res.text();
    return res.json();
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/**
 * Convenience: request that returns text (for endpoints returning plain text or HTML).
 */
export async function requestText(path, opts = {}) {
  return request(path, { ...opts, parseText: 'text' });
}

export default { init, getBase, setToken, setOnPair, request, requestText };
