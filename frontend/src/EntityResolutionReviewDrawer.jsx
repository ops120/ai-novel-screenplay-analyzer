import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  decideEntityResolution,
  listEntityResolutions,
  scanEntityResolutions,
  undoEntityResolution,
} from './entityResolutionApi.js';
import { focusDialog, handleDialogKeyDown } from './dialogFocus.js';
import {
  buildProvisionalSplitPayload,
  decisionVersion,
  handleResolutionConflict,
  provisionalRawMembers,
  selectedProvisionalSourceNodeIds,
} from './entityResolutionReviewState.js';

const STABLE_ALIAS_KINDS = [
  ['proper_name', '正式姓名'],
  ['birth_name', '本名'],
  ['childhood_name', '乳名'],
  ['courtesy_name', '表字'],
  ['dharma_name', '法名'],
  ['dao_name', '道号'],
];

const ALIAS_CONFLICT_CODES = new Set([
  'alias_conflict',
  'alias_ownership_conflict',
  'alias_owner_conflict',
]);

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function itemCode(item) {
  return String(typeof item === 'string' ? item : (item?.code || item?.type || item?.kind || ''))
    .toLowerCase();
}

function itemText(item) {
  if (typeof item === 'string') return item;
  const text = item?.message
    || item?.label
    || item?.reason
    || item?.excerpt
    || item?.quote
    || item?.text
    || item?.surface
    || item?.code
    || '未命名证据';
  return item?.points == null ? text : `${text}（${Number(item.points) >= 0 ? '+' : ''}${item.points}）`;
}

function isAliasConflict(item) {
  return ALIAS_CONFLICT_CODES.has(itemCode(item));
}

function candidateId(candidate) {
  return candidate.resolutionId || candidate.resolution_id || candidate.id;
}

function candidateVersion(candidate) {
  return Number(
    candidate.expectedVersion
      ?? candidate.expected_version
      ?? candidate.resolutionVersion
      ?? candidate.resolution_version
      ?? candidate.version
      ?? 0,
  );
}

function candidateNodes(candidate) {
  const nodes = asList(candidate.nodes);
  const leftValue = candidate.sourceNode
    || candidate.source_node
    || candidate.leftNode
    || candidate.left_node
    || candidate.source
    || candidate.left
    || nodes[0];
  const rightValue = candidate.targetNode
    || candidate.target_node
    || candidate.rightNode
    || candidate.right_node
    || candidate.target
    || candidate.right
    || nodes[1];
  const left = leftValue && typeof leftValue === 'object' ? leftValue : {
    id: leftValue || candidate.sourceNodeId || candidate.source_node_id || candidate.leftNodeId || candidate.left_node_id,
    label: candidate.sourceLabel || candidate.source_label || candidate.leftLabel || candidate.left_label,
  };
  const right = rightValue && typeof rightValue === 'object' ? rightValue : {
    id: rightValue || candidate.targetNodeId || candidate.target_node_id || candidate.rightNodeId || candidate.right_node_id,
    label: candidate.targetLabel || candidate.target_label || candidate.rightLabel || candidate.right_label,
  };
  return [left || {}, right || {}];
}

function nodeTitle(node) {
  return node.label || node.name || node.id || '未命名人物';
}

function candidateConstraints(candidate) {
  return asList(candidate.hardConstraints || candidate.hard_constraints);
}

function candidateBlockers(candidate) {
  return asList(candidate.blockers);
}

function errorDetail(error) {
  return error?.body?.detail || error?.body || {};
}

function defaultChoice(candidate) {
  const [left] = candidateNodes(candidate);
  const suggested = candidate.suggestedCanonicalNodeId
    || candidate.suggested_canonical_node_id
    || candidate.canonicalNodeId
    || candidate.canonical_node_id
    || left.id
    || '';
  const proposedAliasKind = candidate.aliasKind || candidate.alias_kind;
  const aliasKind = STABLE_ALIAS_KINDS.some(([value]) => value === proposedAliasKind)
    ? proposedAliasKind
    : '';
  return {
    canonicalNodeId: suggested,
    registerAlias: false,
    aliasKind,
    overrideBlockers: false,
    selectedProvisionalSourceNodeIds: [],
    reason: '',
  };
}

export default function EntityResolutionReviewDrawer({
  projectId,
  onClose,
  onPendingCountChange,
  onGraphMutation,
}) {
  const dialogRef = useRef(null);
  const openerRef = useRef(null);
  const loadSeqRef = useRef(0);
  const [items, setItems] = useState([]);
  const [choices, setChoices] = useState({});
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState('');
  const [lastDecision, setLastDecision] = useState(null);

  const loadCandidates = useCallback(async () => {
    if (!projectId) return;
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setError('');
    try {
      const result = await listEntityResolutions(projectId, 'pending');
      if (seq !== loadSeqRef.current) return;
      const responseVersion = result.expectedVersion
        ?? result.expected_version
        ?? result.version
        ?? result.resolutionState?.version
        ?? result.resolution_state?.version
        ?? result.resolutionSummary?.version;
      const nextItems = asList(result.items || result.candidates).map(candidate => (
        candidate.expectedVersion != null || candidate.expected_version != null || responseVersion == null
          ? candidate
          : { ...candidate, expectedVersion: responseVersion }
      ));
      setItems(nextItems);
      setChoices(previous => {
        const next = {};
        nextItems.forEach(candidate => {
          const id = candidateId(candidate);
          next[id] = previous[id] || defaultChoice(candidate);
        });
        return next;
      });
      const pending = Number(result.resolutionSummary?.pending ?? result.total ?? nextItems.length);
      onPendingCountChange?.(pending);
    } catch (loadError) {
      if (seq === loadSeqRef.current) setError(loadError.message || '候选加载失败');
    } finally {
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, [projectId, onPendingCountChange]);

  useEffect(() => {
    openerRef.current = document.activeElement;
    focusDialog(dialogRef.current);
    return () => openerRef.current?.focus?.();
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => loadCandidates(), 0);
    return () => {
      clearTimeout(timer);
      loadSeqRef.current += 1;
    };
  }, [loadCandidates]);

  const pendingLabel = useMemo(() => `${items.length} 项待复核`, [items.length]);

  const updateChoice = (id, patch) => {
    setChoices(previous => ({
      ...previous,
      [id]: { ...(previous[id] || {}), ...patch },
    }));
  };

  const handleConflict = useCallback((mutationError, options = {}) => (
    handleResolutionConflict(mutationError, {
      reload: loadCandidates,
      setError,
      ...options,
    })
  ), [loadCandidates]);

  const handleScan = async () => {
    setScanning(true);
    setError('');
    try {
      await scanEntityResolutions(projectId);
      await loadCandidates();
    } catch (scanError) {
      setError(scanError.message || '扫描失败');
    } finally {
      setScanning(false);
    }
  };

  const handleAccept = async (candidate) => {
    const id = candidateId(candidate);
    const version = candidateVersion(candidate);
    const choice = choices[id] || defaultChoice(candidate);
    const [left, right] = candidateNodes(candidate);
    const constraints = candidateConstraints(candidate);
    const blockers = candidateBlockers(candidate);
    const aliasConflict = [...constraints, ...blockers].some(isAliasConflict);
    const nonAliasHardConstraints = constraints.filter(item => !isAliasConflict(item));
    const nonOverrideableBlockers = blockers.filter(item => !isAliasConflict(item) && item?.overrideable === false);
    const overrideableBlockers = blockers.filter(item => !isAliasConflict(item) && item?.overrideable !== false);

    if (nonAliasHardConstraints.length || nonOverrideableBlockers.length) {
      setError('该候选存在不可覆盖的安全约束，不能接受。');
      return;
    }
    if (choice.registerAlias && aliasConflict) {
      setError('该姓名已由其他人物占用；仍可选择“只映射本次出现”。');
      updateChoice(id, { registerAlias: false });
      return;
    }
    if (choice.registerAlias && !choice.aliasKind) {
      setError('登记可复用别名前，请选择稳定姓名类型。');
      return;
    }
    if (overrideableBlockers.length && !choice.overrideBlockers) {
      setError('请先展开并确认 blocker 风险，再显式覆盖。');
      return;
    }

    const canonical = [left, right].find(node => String(node.id) === String(choice.canonicalNodeId));
    const mode = choice.registerAlias ? '并登记为可复用别名' : '只映射本次出现';
    if (!window.confirm(`确认以“${nodeTitle(canonical || left)}”为规范人物，${mode}？`)) return;

    setBusyId(id);
    setError('');
    try {
      const result = await decideEntityResolution(projectId, id, {
        action: 'accept',
        expected_version: version,
        canonical_node_id: choice.canonicalNodeId,
        map_occurrence: true,
        register_alias: Boolean(choice.registerAlias),
        alias_kind: choice.registerAlias ? choice.aliasKind : null,
        override_blockers: Boolean(overrideableBlockers.length && choice.overrideBlockers),
        reason: choice.reason.trim() || undefined,
      });
      setLastDecision({
        id,
        expectedVersion: decisionVersion(result, version),
        action: 'accept',
        label: `已接受 ${nodeTitle(left)} / ${nodeTitle(right)}`,
      });
      await onGraphMutation?.();
      await loadCandidates();
    } catch (acceptError) {
      if (await handleConflict(acceptError, {
        onMapOnly: () => updateChoice(id, { registerAlias: false }),
      })) return;
      const detail = errorDetail(acceptError);
      setError(detail.message || acceptError.message || '接受失败');
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async (candidate) => {
    const id = candidateId(candidate);
    const version = candidateVersion(candidate);
    const choice = choices[id] || defaultChoice(candidate);
    setBusyId(id);
    setError('');
    try {
      const result = await decideEntityResolution(projectId, id, {
        action: 'reject',
        expected_version: version,
        reason: choice.reason.trim() || undefined,
      });
      const [left, right] = candidateNodes(candidate);
      setLastDecision({
        id,
        expectedVersion: decisionVersion(result, version),
        action: 'reject',
        label: `已判定暂非同一人物：${nodeTitle(left)} / ${nodeTitle(right)}`,
      });
      await loadCandidates();
    } catch (rejectError) {
      if (await handleConflict(rejectError)) return;
      const detail = errorDetail(rejectError);
      setError(detail.message || rejectError.message || '驳回失败');
    } finally {
      setBusyId(null);
    }
  };

  const handleSplitProvisional = async (candidate) => {
    const id = candidateId(candidate);
    const version = candidateVersion(candidate);
    const choice = choices[id] || defaultChoice(candidate);
    const payload = buildProvisionalSplitPayload(
      candidate,
      choice.selectedProvisionalSourceNodeIds,
      { expectedVersion: version, reason: choice.reason },
    );
    if (!payload) {
      setError('缺少要拆分的原始人物 occurrence，未发送整组拆分请求。');
      return;
    }
    const sourceNodeIds = payload.source_node_ids;
    if (!window.confirm(`确认拆分选中的 ${sourceNodeIds.length} 个 occurrence，并停止将它们作为一组展示？`)) return;

    setBusyId(id);
    setError('');
    try {
      const result = await decideEntityResolution(projectId, id, payload);
      const [left, right] = candidateNodes(candidate);
      setLastDecision({
        id,
        expectedVersion: decisionVersion(result, version),
        action: 'split_provisional',
        label: `已停止同名暂聚：${nodeTitle(left)} / ${nodeTitle(right)}`,
      });
      await onGraphMutation?.();
      await loadCandidates();
    } catch (splitError) {
      if (await handleConflict(splitError)) return;
      const detail = errorDetail(splitError);
      setError(detail.message || splitError.message || '拆分暂聚失败');
    } finally {
      setBusyId(null);
    }
  };

  const handleUndo = async () => {
    if (!lastDecision) return;
    setBusyId(lastDecision.id);
    setError('');
    try {
      await undoEntityResolution(projectId, lastDecision.id, {
        expected_version: lastDecision.expectedVersion,
        reason: '撤销上一步',
      });
      if (lastDecision.action !== 'reject') await onGraphMutation?.();
      setLastDecision(null);
      await loadCandidates();
    } catch (undoError) {
      if (await handleConflict(undoError)) return;
      const detail = errorDetail(undoError);
      setError(detail.message || undoError.message || '撤销失败');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="nl-config-overlay" onClick={onClose}>
      <aside
        ref={dialogRef}
        className="nl-config-modal nl-entity-review-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="疑似同一人物复核"
        onClick={event => event.stopPropagation()}
        onKeyDown={event => handleDialogKeyDown(dialogRef.current, event, onClose)}
      >
        <div className="nl-config-modal-header">
          <div>
            <h3>疑似同一人物</h3>
            <p className="nl-resolution-subtitle">{pendingLabel} · 人工决定不会删除原始图事实</p>
          </div>
          <button className="nl-config-modal-close" onClick={onClose} aria-label="关闭人物复核">×</button>
        </div>

        <div className="nl-resolution-toolbar">
          <button className="nl-btn outline" onClick={handleScan} disabled={loading || scanning || Boolean(busyId)}>
            {scanning ? '扫描中…' : '重新扫描'}
          </button>
          <span>接受后可撤销；驳回也可撤销并重新打开候选。</span>
        </div>

        {lastDecision && (
          <div className="nl-resolution-undo" role="status">
            <span>{lastDecision.label}</span>
            <button onClick={handleUndo} disabled={Boolean(busyId)}>撤销上一步</button>
          </div>
        )}

        {error && <div className="nl-resolution-error" role="alert">{error}</div>}

        <div className="nl-config-modal-body nl-resolution-list">
          {loading && <div className="nl-resolution-empty">正在加载候选…</div>}
          {!loading && items.length === 0 && (
            <div className="nl-resolution-empty">当前没有待复核人物。可重新扫描寻找候选。</div>
          )}

          {!loading && items.map(candidate => {
            const id = candidateId(candidate);
            const choice = choices[id] || defaultChoice(candidate);
            const [left, right] = candidateNodes(candidate);
            const reasons = asList(candidate.reasons);
            const evidence = asList(candidate.evidence || candidate.evidenceItems || candidate.evidence_items);
            const constraints = candidateConstraints(candidate);
            const blockers = candidateBlockers(candidate);
            const rawMembers = provisionalRawMembers(candidate);
            const selectedRawMemberIds = selectedProvisionalSourceNodeIds(
              rawMembers,
              choice.selectedProvisionalSourceNodeIds,
            );
            const aliasConflict = [...constraints, ...blockers].some(isAliasConflict);
            const hardBlockers = [
              ...constraints.filter(item => !isAliasConflict(item)),
              ...blockers.filter(item => !isAliasConflict(item) && item?.overrideable === false),
            ];
            const overrideableBlockers = blockers.filter(item => !isAliasConflict(item) && item?.overrideable !== false);
            const decisionBusy = busyId === id;
            const provisional = candidate.identityStatus === 'provisional'
              || candidate.identity_status === 'provisional'
              || candidate.provisional === true
              || Boolean(candidate.provisionalDisplayGroupId)
              || Boolean(candidate.provisional_display_group_id)
              || Boolean(candidate.provisionalGroup)
              || candidate.kind === 'provisional_display_group'
              || candidate.type === 'provisional_display_group'
              || rawMembers.length > 0
              || left.identityStatus === 'provisional'
              || left.identity_status === 'provisional'
              || right.identityStatus === 'provisional'
              || right.identity_status === 'provisional';
            const acceptDisabled = Boolean(
              busyId
              || hardBlockers.length
              || (overrideableBlockers.length && !choice.overrideBlockers)
              || !choice.canonicalNodeId
              || (choice.registerAlias && (!choice.aliasKind || aliasConflict)),
            );

            return (
              <article className="nl-resolution-card" key={id}>
                <div className="nl-resolution-card-head">
                  <div className="nl-resolution-pair">
                    {[left, right].map((node, index) => (
                      <label className="nl-resolution-person" key={node.id || index}>
                        <input
                          type="radio"
                          name={`canonical-${id}`}
                          value={node.id || ''}
                          checked={String(choice.canonicalNodeId) === String(node.id)}
                          onChange={() => updateChoice(id, { canonicalNodeId: node.id })}
                          disabled={Boolean(busyId)}
                        />
                        <span>
                          <strong>{nodeTitle(node)}</strong>
                          <small>{[node.sect, node.chapter, node.id].filter(Boolean).join(' · ')}</small>
                        </span>
                      </label>
                    ))}
                  </div>
                  <span className="nl-resolution-score">证据点 {candidate.evidencePoints ?? candidate.evidence_points ?? candidate.score ?? 0}</span>
                </div>

                {reasons.length > 0 && (
                  <div className="nl-resolution-reasons">
                    <h4>判断原因</h4>
                    <ul>{reasons.map((reason, index) => <li key={`${itemCode(reason)}-${index}`}>{itemText(reason)}</li>)}</ul>
                  </div>
                )}

                <div className="nl-resolution-evidence">
                  <h4>原文证据</h4>
                  {evidence.length > 0
                    ? evidence.map((item, index) => (
                      <blockquote key={`${itemCode(item)}-${index}`}>
                        {itemText(item)}
                        {(item?.chapter || item?.stage) && <cite>{[item.chapter, item.stage].filter(Boolean).join(' · ')}</cite>}
                      </blockquote>
                    ))
                    : <p>暂无可展示的原文摘录，请结合原因与人物上下文审阅。</p>}
                </div>

                {(constraints.length > 0 || blockers.length > 0) && (
                  <div className="nl-resolution-blockers">
                    <h4>安全约束与 blocker</h4>
                    <ul>
                      {[...constraints, ...blockers].map((item, index) => (
                        <li key={`${itemCode(item)}-${index}`}>{itemText(item)}</li>
                      ))}
                    </ul>
                    {aliasConflict && (
                      <p className="nl-resolution-alias-note">
                        姓名归属冲突仅阻止登记为可复用别名；这不代表两人确定不同，仍可只映射本次出现。
                      </p>
                    )}
                    {hardBlockers.length > 0 && <p>存在不可覆盖的安全约束，本候选不能接受。</p>}
                    {overrideableBlockers.length > 0 && (
                      <details className="nl-resolution-override-details">
                        <summary>展开风险说明与人工覆盖选项</summary>
                        <p>覆盖后仍保留原始关系事实，并记录操作人、理由与被覆盖的 blocker。</p>
                        <label className="nl-resolution-override">
                          <input
                            type="checkbox"
                            checked={Boolean(choice.overrideBlockers)}
                            onChange={event => updateChoice(id, { overrideBlockers: event.target.checked })}
                            disabled={Boolean(busyId)}
                          />
                          我已阅读风险说明，人工覆盖这些 blocker（会记录审计）
                        </label>
                      </details>
                    )}
                  </div>
                )}

                <fieldset className="nl-resolution-mode" disabled={Boolean(busyId)}>
                  <legend>接受方式</legend>
                  <label>
                    <input
                      type="radio"
                      name={`mode-${id}`}
                      checked={!choice.registerAlias}
                      onChange={() => updateChoice(id, { registerAlias: false })}
                    />
                    只映射本次出现（推荐）
                  </label>
                  <label title={aliasConflict ? '姓名已由其他人物占用，仅可只映射本次出现' : ''}>
                    <input
                      type="radio"
                      name={`mode-${id}`}
                      checked={Boolean(choice.registerAlias)}
                      onChange={() => updateChoice(id, { registerAlias: true })}
                      disabled={aliasConflict}
                    />
                    登记为可复用的稳定姓名
                  </label>
                  {choice.registerAlias && (
                    <select
                      value={choice.aliasKind}
                      onChange={event => updateChoice(id, { aliasKind: event.target.value })}
                      aria-label="稳定姓名类型"
                    >
                      <option value="">请选择姓名类型</option>
                      {STABLE_ALIAS_KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  )}
                  <p>只映射并接受一个 occurrence 不会确认整组，也不会把同名暂聚升级为正式 canonical identity。</p>
                </fieldset>

                {provisional && (
                  <div className="nl-resolution-provisional">
                    <div>
                      <strong>同名暂聚（未确认身份）</strong>
                      <p>仅用于当前展示；如果这些人物不应继续暂聚，可拆分并停止暂聚。</p>
                      {rawMembers.length > 0 ? (
                        <fieldset className="nl-resolution-provisional-members" disabled={Boolean(busyId)}>
                          <legend>选择要停止暂聚的原始出现</legend>
                          {rawMembers.map(member => {
                            const selected = choice.selectedProvisionalSourceNodeIds || [];
                            const checked = selected.includes(member.id);
                            return (
                              <label key={member.id}>
                                <input
                                  type="checkbox"
                                  name={`provisional-member-${id}`}
                                  checked={checked}
                                  onChange={event => updateChoice(id, {
                                    selectedProvisionalSourceNodeIds: event.target.checked
                                      ? [...selected, member.id]
                                      : selected.filter(sourceId => sourceId !== member.id),
                                  })}
                                />
                                <span>{member.label} <small>{member.id}</small></span>
                              </label>
                            );
                          })}
                        </fieldset>
                      ) : (
                        <p role="status">后端未提供可拆分的 raw occurrence，不能猜测成员。</p>
                      )}
                    </div>
                    <button
                      className="nl-btn outline"
                      onClick={() => handleSplitProvisional(candidate)}
                      disabled={Boolean(busyId) || selectedRawMemberIds.length === 0}
                    >
                      停止暂聚（{selectedRawMemberIds.length}）
                    </button>
                  </div>
                )}

                <label className="nl-resolution-reason-input">
                  <span>复核说明（可选）</span>
                  <textarea
                    rows={2}
                    value={choice.reason}
                    onChange={event => updateChoice(id, { reason: event.target.value })}
                    disabled={Boolean(busyId)}
                    placeholder="记录判断依据，便于后续审计"
                  />
                </label>

                <div className="nl-resolution-actions">
                  <button className="nl-btn outline" onClick={() => handleReject(candidate)} disabled={Boolean(busyId)}>
                    {decisionBusy ? '处理中…' : '不是同一人物'}
                  </button>
                  <button className="nl-btn accent" onClick={() => handleAccept(candidate)} disabled={acceptDisabled}>
                    {decisionBusy ? '处理中…' : '接受映射'}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      </aside>
    </div>
  );
}
