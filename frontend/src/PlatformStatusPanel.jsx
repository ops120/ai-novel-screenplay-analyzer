/**
 * PlatformStatusPanel
 * Displays platform connection status, API/schema versions, worker status,
 * client scope, and deprecation notices.
 */

import { useConnectionStore } from './connectionStore.js';

export default function PlatformStatusPanel({ onClose }) {
  const { status, error, platformStatus, hasToken, disconnect, refreshStatus } =
    useConnectionStore();

  const ps = platformStatus;

  return (
    <div className="nl-platform-panel" role="region" aria-label="Platform status">
      <div className="nl-platform-panel-header">
        <h3>Platform Status</h3>
        {onClose && (
          <button className="nl-platform-panel-close" onClick={onClose} aria-label="Close">
            &times;
          </button>
        )}
      </div>

      <div className="nl-platform-panel-body">
        {/* Connection status */}
        <div className="nl-platform-row">
          <span className="nl-platform-label">Connection</span>
          <span className={`nl-platform-value nl-platform-status-${status}`}>
            {status === 'connected' && 'Connected'}
            {status === 'disconnected' && 'Disconnected'}
            {status === 'error' && `Error: ${error}`}
          </span>
        </div>

        {/* Auth mode */}
        <div className="nl-platform-row">
          <span className="nl-platform-label">Auth</span>
          <span className="nl-platform-value">
            {hasToken ? 'External token' : 'Browser cookie'}
          </span>
        </div>

        {ps && (
          <>
            {/* API version */}
            <div className="nl-platform-row">
              <span className="nl-platform-label">API Version</span>
              <span className="nl-platform-value">{ps.apiVersion || '---'}</span>
            </div>

            {/* Schema version */}
            <div className="nl-platform-row">
              <span className="nl-platform-label">Schema Version</span>
              <span className="nl-platform-value">{ps.schemaVersion || '---'}</span>
            </div>

            {/* Ready status */}
            <div className="nl-platform-row">
              <span className="nl-platform-label">Ready</span>
              <span className={`nl-platform-value ${ps.ready ? 'nl-ready-ok' : 'nl-ready-fail'}`}>
                {ps.ready ? 'Yes' : 'No'}
              </span>
            </div>

            {/* Worker status */}
            <div className="nl-platform-row">
              <span className="nl-platform-label">Workers</span>
              <span className="nl-platform-value">{ps.workers}</span>
            </div>

            {/* Client scope */}
            {ps.scope && (
              <div className="nl-platform-row">
                <span className="nl-platform-label">Scope</span>
                <span className="nl-platform-value">{ps.scope}</span>
              </div>
            )}

            {/* Deprecation notice */}
            {ps.deprecationNotice && (
              <div className="nl-platform-deprecation" role="alert">
                {ps.deprecationNotice}
              </div>
            )}
          </>
        )}
      </div>

      <div className="nl-platform-panel-footer">
        <button className="nl-pill" onClick={() => refreshStatus()}>
          Refresh
        </button>
        {hasToken && (
          <button className="nl-pill" onClick={() => disconnect()}>
            Disconnect
          </button>
        )}
      </div>
    </div>
  );
}
