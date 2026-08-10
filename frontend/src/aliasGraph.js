// aliasGraph.js
// 异名同人：别名节点渲染辅助（纯函数，便于单测）。

// 生成「别名节点 → 主名节点」的虚线同人连边列表。
// 若图中已存在显式边（source→target），跳过，避免重复连线。
export function buildAliasLinks(nodes, edges) {
  const explicit = new Set(
    (edges || []).map(e => `${String(e.source)}>${String(e.target)}`),
  );
  const links = [];
  for (const n of nodes || []) {
    if (!n || !n.alias_of) continue;
    const from = String(n.id);
    const to = String(n.alias_of);
    if (from === to) continue;
    if (explicit.has(`${from}>${to}`)) continue;
    links.push({ source: from, target: to });
  }
  return links;
}

// 节点是否为弱化显示的别名节点。
export function isAliasNode(node) {
  return Boolean(node && node.alias_of);
}

// 按关键字过滤人物名列表（大小写不敏感的子串匹配）。
export function filterLabelsByQuery(labels, query) {
  const q = (query || '').trim().toLowerCase();
  if (!q) return labels;
  return labels.filter(l => String(l).toLowerCase().includes(q));
}

// 按关键字过滤别名映射（别名或主名命中即保留）。
export function filterAliasesByQuery(aliases, query) {
  const q = (query || '').trim().toLowerCase();
  if (!q) return aliases;
  return aliases.filter(a =>
    String(a.alias_label || '').toLowerCase().includes(q) ||
    String(a.main_label || '').toLowerCase().includes(q)
  );
}