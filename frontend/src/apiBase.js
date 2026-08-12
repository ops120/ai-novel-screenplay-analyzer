export function resolveApiBase({ envBase } = {}) {
  if (typeof envBase === 'string' && envBase.trim()) {
    return envBase.trim();
  }
  return '/api';
}

// v29: httpClient.js now owns the single fetch entry point.
// All stores and API modules should import { request } from './httpClient.js'
// instead of calling bare fetch('/api/...'). resolveApiBase is kept for
// backwards compatibility; httpClient.init() calls it internally.

