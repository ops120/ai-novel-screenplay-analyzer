import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useStore } from './store.js';
import { listAliases, createAlias, deleteAlias } from './aliasApi.js';
import { filterLabelsByQuery, filterAliasesByQuery } from './aliasGraph.js';

const ALIAS_ERROR_LABELS = {
  labels_required: '别名和主名都不能为空',
  alias_equals_main: '别名和主名不能相同',
  label_not_in_graph: '名字不在当前图谱中，请确认已分析完成',
  alias_exists: '该别名已存在映射',
  alias_cycle: '该映射会造成循环，已拒绝',
  project_not_found: '项目不存在',
};

// 可输入搜索的下拉：直接打字过滤候选，点击/回车选中，Esc 关闭。
function SearchableSelect({ id, placeholder, options, value, onChange }) {
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [focusedIndex, setFocusedIndex] = useState(-1);
  const boxRef = useRef(null);

  useEffect(() => {
    setText(value || '');
  }, [value]);

  useEffect(() => {
    const handler = (e) => {
      if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  const filtered = filterLabelsByQuery(options, text);

  const pick = (label) => {
    onChange(label);
    setText(label);
    setOpen(false);
    setFocusedIndex(-1);
  };

  return (
    <div className="alias-combobox" ref={boxRef}>
      <input
        id={id}
        className="alias-select"
        type="text"
        role="combobox"
        aria-expanded={open}
        placeholder={placeholder}
        value={text}
        onChange={e => {
          setText(e.target.value);
          onChange(e.target.value);
          setOpen(true);
          setFocusedIndex(-1);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={e => {
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setFocusedIndex(i => (filtered.length === 0 ? -1 : (i + 1) % filtered.length));
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setFocusedIndex(i => (filtered.length === 0 ? -1 : (i - 1 + filtered.length) % filtered.length));
          } else if (e.key === 'Enter') {
            const target = focusedIndex >= 0 ? filtered[focusedIndex] : filtered[0];
            if (target) {
              e.preventDefault();
              pick(target);
            }
          } else if (e.key === 'Escape') {
            setOpen(false);
          }
        }}
      />
      {open && filtered.length > 0 && (
        <ul className="alias-combobox-list" role="listbox">
          {filtered.map((label, idx) => (
            <li
              key={label}
              role="option"
              aria-selected={idx === focusedIndex}
              className={`alias-combobox-item${idx === focusedIndex ? ' active' : ''}`}
              onMouseDown={e => e.preventDefault()}
              onClick={() => pick(label)}
              onMouseEnter={() => setFocusedIndex(idx)}
            >
              {label}
            </li>
          ))}
        </ul>
      )}
      {open && filtered.length === 0 && (
        <div className="alias-combobox-empty">无匹配人物名</div>
      )}
    </div>
  );
}

export default function AliasPanel({ projectId, onChanged }) {
  const nodes = useStore(state => state.nodes);
  const [aliases, setAliases] = useState([]);
  const [aliasLabel, setAliasLabel] = useState('');
  const [mainLabel, setMainLabel] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState('');

  const labelOptions = useMemo(() => {
    const seen = new Set();
    const out = [];
    for (const n of nodes || []) {
      if (n && n.label && !seen.has(n.label)) {
        seen.add(n.label);
        out.push(n.label);
      }
    }
    return out.sort((a, b) => String(a).localeCompare(String(b), 'zh-Hans-CN'));
  }, [nodes]);

  const visibleLabels = filterLabelsByQuery(labelOptions, query);
  const visibleAliases = filterAliasesByQuery(aliases, query);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    setError('');
    listAliases(projectId)
      .then(rows => { if (!cancelled) setAliases(rows); })
      .catch(() => { if (!cancelled) setError('加载别名列表失败'); });
    return () => { cancelled = true; };
  }, [projectId]);

  const refresh = async () => {
    const rows = await listAliases(projectId);
    setAliases(rows);
  };

  const handleAdd = async () => {
    const aliasTrim = aliasLabel.trim();
    const mainTrim = mainLabel.trim();
    if (!aliasTrim || !mainTrim) {
      setError('请填写别名和主名');
      return;
    }
    if (!labelOptions.includes(aliasTrim) || !labelOptions.includes(mainTrim)) {
      setError('别名和主名都需从人物列表中选择');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await createAlias(projectId, aliasTrim, mainTrim);
      setAliasLabel('');
      setMainLabel('');
      await refresh();
      if (onChanged) onChanged();
    } catch (e) {
      setError(ALIAS_ERROR_LABELS[e.errorCode] || e.message || '添加失败');
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (aliasId) => {
    setBusy(true);
    setError('');
    try {
      await deleteAlias(projectId, aliasId);
      await refresh();
      if (onChanged) onChanged();
    } catch (e) {
      setError('删除失败，请重试');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="alias-panel">
      <input
        className="alias-search"
        type="search"
        placeholder="搜索人物名，过滤候选与映射列表…"
        value={query}
        onChange={e => setQuery(e.target.value)}
      />
      <div className="alias-panel-form">
        <label className="alias-panel-label" htmlFor="alias-alias-select">别名（要合并掉的名字）</label>
        <SearchableSelect
          id="alias-alias-select"
          placeholder="输入或选择要合并掉的别名…"
          options={visibleLabels}
          value={aliasLabel}
          onChange={setAliasLabel}
        />
        <label className="alias-panel-label" htmlFor="alias-main-select">主名（保留的名字）</label>
        <SearchableSelect
          id="alias-main-select"
          placeholder="输入或选择要保留的主名…"
          options={visibleLabels}
          value={mainLabel}
          onChange={setMainLabel}
        />
        <button
          type="button"
          className="ghost-button alias-panel-add"
          onClick={handleAdd}
          disabled={busy || !projectId}
        >
          {busy ? '处理中…' : '添加映射'}
        </button>
        {error && <div className="alias-panel-error">{error}</div>}
      </div>
      <div className="alias-panel-list">
        <div className="alias-panel-list-title">已建映射（{visibleAliases.length}{query.trim() ? ` / 共 ${aliases.length}` : ''}）</div>
        {visibleAliases.length === 0 ? (
          <div className="alias-panel-empty">{query.trim() ? '没有匹配的映射' : '暂无别名映射，添加后可修正图谱'}</div>
        ) : (
          <ul className="alias-list">
            {visibleAliases.map(a => (
              <li key={a.id} className="alias-row">
                <span className="alias-row-text">{a.alias_label} → {a.main_label}</span>
                <button
                  type="button"
                  className="ghost-button danger"
                  onClick={() => handleDelete(a.id)}
                  disabled={busy}
                >
                  删除
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}