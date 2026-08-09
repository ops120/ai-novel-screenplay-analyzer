const PROVISIONAL_MEMBER_METADATA_FIELDS = [
  'sect',
  'chapter',
  'membershipId',
  'membershipVersion',
  'identityStatus',
];

export function provisionalRawMembers(candidate = {}) {
  const values = Array.isArray(candidate?.provisionalRawMembers)
    ? candidate.provisionalRawMembers
    : (Array.isArray(candidate?.provisionalRawNodeIds) ? candidate.provisionalRawNodeIds : []);
  const seen = new Set();
  const members = [];

  values.forEach((value) => {
    const rawId = typeof value === 'object' && value !== null
      ? value.id
      : value;
    if (rawId == null || String(rawId).trim() === '') return;
    const id = String(rawId);
    if (seen.has(id)) return;
    seen.add(id);
    const label = typeof value === 'object' && value !== null
      ? (value.label ?? id)
      : id;
    const member = { id, label: String(label || id) };
    if (typeof value === 'object' && value !== null) {
      PROVISIONAL_MEMBER_METADATA_FIELDS.forEach((field) => {
        if (Object.prototype.hasOwnProperty.call(value, field)) {
          member[field] = value[field];
        }
      });
    }
    members.push(member);
  });

  return members;
}

export function selectedProvisionalSourceNodeIds(members, selectedIds) {
  const selected = new Set((Array.isArray(selectedIds) ? selectedIds : []).map(String));
  return (Array.isArray(members) ? members : [])
    .map(member => String(member?.id ?? ''))
    .filter((id, index, ids) => id && selected.has(id) && ids.indexOf(id) === index);
}

export function buildProvisionalSplitPayload(candidate, selectedIds, {
  expectedVersion,
  reason,
} = {}) {
  const sourceNodeIds = selectedProvisionalSourceNodeIds(
    provisionalRawMembers(candidate),
    selectedIds,
  );
  if (sourceNodeIds.length === 0) return null;

  const payload = {
    action: 'split_provisional',
    expected_version: expectedVersion
      ?? candidate?.expectedVersion
      ?? candidate?.expected_version
      ?? candidate?.resolutionVersion
      ?? candidate?.resolution_version,
    source_node_ids: sourceNodeIds,
  };
  const trimmedReason = String(reason ?? '').trim();
  if (trimmedReason) payload.reason = trimmedReason;
  return payload;
}

export function decisionVersion(result, fallback) {
  const value = result?.expectedVersion
    ?? result?.expected_version
    ?? result?.resolutionVersion
    ?? result?.resolution_version
    ?? result?.resolutionState?.version
    ?? result?.resolution_state?.version
    ?? result?.currentVersion
    ?? result?.current_version
    ?? result?.version
    ?? (Number(fallback) + 1);
  const version = Number(value);
  return Number.isFinite(version) ? version : Number(fallback) + 1;
}

export async function handleResolutionConflict(error, {
  reload,
  setError,
  onMapOnly,
} = {}) {
  if (Number(error?.status) !== 409) return false;

  const detail = error?.body?.detail || error?.body || {};
  const mapOnlyAllowed = detail?.map_only_allowed === true;
  if (mapOnlyAllowed) onMapOnly?.();
  await reload?.();

  const refreshMessage = '数据已变化，已刷新。';
  const message = mapOnlyAllowed
    ? `${detail.message || error?.message || '该别名不能安全全局复用'}。仍可选择“只映射本次出现”。${refreshMessage}`
    : refreshMessage;
  setError?.(message);
  return true;
}
