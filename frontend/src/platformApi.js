// platformApi.js
// v1 API wrapper — only calls /api/v1/* endpoints when VITE_PLATFORM_API_V1 is set.
//
// When the platform v1 flag is not set, endpoints remain at /api/* (legacy paths).
// All requests go through httpClient (unified auth, request IDs, error handling).

import { request as httpReq } from './httpClient.js';

let _v1Enabled = false;

/**
 * Configure platform API.
 * @param {object} opts
 * @param {boolean} [opts.v1]  Enable v1 endpoints (/api/v1/*)
 */
export function configure(opts = {}) {
  if (opts.v1 !== undefined) _v1Enabled = !!opts.v1;
}

/** Check if v1 endpoints are active. */
export function isV1() {
  return _v1Enabled;
}

/**
 * Build the API path for a given endpoint.
 * When v1 is enabled, endpoints are prefixed with /v1.
 * @param {string} endpoint  e.g. "/projects/p1/tasks"
 * @returns {string}
 */
export function buildPath(endpoint) {
  if (_v1Enabled) return `/v1${endpoint}`;
  return endpoint;
}

/**
 * Make an API request via httpClient.
 * @param {string} endpoint  Endpoint path (without base or /v1 prefix)
 * @param {object} [opts]    fetch options + httpClient extras (parseText, timeout)
 * @returns {Promise<any>}
 */
export async function request(endpoint, opts = {}) {
  return httpReq(buildPath(endpoint), opts);
}

/**
 * Convenience: request that returns text.
 * @param {string} endpoint
 * @param {object} [opts]
 * @returns {Promise<string>}
 */
export async function requestText(endpoint, opts = {}) {
  return httpReq(buildPath(endpoint), { ...opts, parseText: 'text' });
}

export default { configure, isV1, buildPath, request, requestText };
