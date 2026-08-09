import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const appCss = readFileSync(new URL('./App.css', import.meta.url), 'utf8');
const indexCss = readFileSync(new URL('./index.css', import.meta.url), 'utf8');
const css = `${indexCss}\n${appCss}`;
const reviewDrawerUrl = new URL('./EntityResolutionReviewDrawer.jsx', import.meta.url);
const reviewDrawerJsx = existsSync(fileURLToPath(reviewDrawerUrl))
  ? readFileSync(reviewDrawerUrl, 'utf8')
  : '';
const appJsx = readFileSync(new URL('./App.jsx', import.meta.url), 'utf8');

test('defines the editorial palette with a system sans UI', () => {
  for (const token of ['#f5f3ee', '#ffffff', '#fafaf7', '#1a1a1a', '#5a5a5a', '#8e8e8e', '#e6e4dd', '#b8323a', '#a87939', '#f7e8e9']) {
    assert.match(css.toLowerCase(), new RegExp(token));
  }
  assert.match(indexCss, /system-ui/);
  assert.doesNotMatch(css, /\bInter\b|#667eea/i);
});

test('lays out the four main workspace zones on the app grid', () => {
  assert.match(appCss, /\.nl-app\s*\{[\s\S]*?grid-template-columns:\s*60px\s+1fr\s+320px/);
  assert.match(appCss, /\.nl-app\s*\{[\s\S]*?grid-template-rows:\s*54px\s+1fr/);
  for (const [selector, placement] of [
    ['.nl-topbar', 'grid-column: 1 / -1'],
    ['.nl-rail', 'grid-column: 1'],
    ['.nl-main', 'grid-column: 2'],
    ['.nl-inspector', 'grid-column: 3'],
  ]) {
    assert.match(appCss, new RegExp(`${selector.replace('.', '\\.')}\\s*\\{[\\s\\S]*?${placement}`));
  }
});

test('visually distinguishes empty, placeholder, and rendered graph canvas states', () => {
  for (const selector of ['nl-graph-wrap', 'nl-graph-empty', 'nl-graph-empty-card', 'nl-graph-placeholder', 'nl-graph-canvas-bg', 'nl-graph-canvas-grid', 'nl-corner']) {
    assert.match(appCss, new RegExp(`\\.${selector}\\s*\\{`));
  }
});

test('has compact responsive workspace contracts and reduced motion', () => {
  assert.match(appCss, /@media\s*\(max-width:\s*720px\)/);
  assert.match(appCss, /@media\s*\(max-width:\s*520px\)/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.doesNotMatch(appCss, /grid-template-rows:\s*340px\s+620px\s+620px/);
});

test('bounds the desktop graph sizing chain to prevent ResizeObserver growth loops', () => {
  assert.match(appCss, /\.nl-main\s*\{[\s\S]*?display:\s*flex[\s\S]*?overflow:\s*hidden/);
  assert.match(appCss, /\.nl-graph-wrap\s*\{[\s\S]*?flex:\s*1[\s\S]*?overflow:\s*hidden/);
  assert.match(appCss, /\.nl-inspector\s*\{[\s\S]*?overflow:\s*hidden/);
  assert.match(appCss, /\.focus-mode\s+\.nl-graph-wrap\s*\{[\s\S]*?position:\s*fixed/);
});

test('entity review drawer bounds evidence and exposes blocker, override, and undo states', () => {
  for (const selector of [
    'nl-entity-review-drawer',
    'nl-resolution-card',
    'nl-resolution-evidence',
    'nl-resolution-blockers',
    'nl-resolution-override',
    'nl-resolution-undo',
    'nl-resolution-provisional',
  ]) {
    assert.match(appCss, new RegExp(`\\.${selector}\\s*\\{`));
  }
  assert.match(
    appCss,
    /\.nl-entity-review-drawer\s*\{[\s\S]*?width:\s*min\(620px,\s*100vw\)[\s\S]*?max-width:\s*100vw/,
  );
  assert.match(
    appCss,
    /\.nl-resolution-evidence\s*\{[\s\S]*?overflow-wrap:\s*anywhere/,
  );
});

test('entity review drawer declares modal focus handling and auditable actions', () => {
  assert.match(reviewDrawerJsx, /role="dialog"/);
  assert.match(reviewDrawerJsx, /aria-modal="true"/);
  assert.match(reviewDrawerJsx, /focusDialog/);
  assert.match(reviewDrawerJsx, /handleDialogKeyDown/);
  assert.match(reviewDrawerJsx, /override_blockers/);
  assert.match(reviewDrawerJsx, /split_provisional/);
  assert.match(reviewDrawerJsx, /source_node_ids/);
  assert.match(reviewDrawerJsx, /provisionalRawMembers/);
  assert.match(reviewDrawerJsx, /name={`provisional-member-\$\{id\}`}/);
  assert.match(reviewDrawerJsx, /selectedProvisionalSourceNodeIds/);
  assert.doesNotMatch(reviewDrawerJsx, /\[left\.id,\s*right\.id\]/);
  assert.match(reviewDrawerJsx, /接受一个 occurrence 不会确认整组/);
  assert.match(reviewDrawerJsx, /姓名归属冲突仅阻止登记为可复用别名/);
  assert.match(reviewDrawerJsx, /只映射本次出现/);
  assert.match(reviewDrawerJsx, /撤销上一步/);
  assert.equal(
    (reviewDrawerJsx.match(/await handleConflict\(/g) || []).length,
    4,
    'accept/reject/split/undo must all await the shared 409 handler',
  );
  assert.doesNotMatch(reviewDrawerJsx, /actual_version/);
  assert.match(appJsx, /EntityResolutionReviewDrawer/);
  assert.match(appJsx, /疑似人物/);
  assert.match(appJsx, /refreshCurrentProjectData/);
  assert.match(appJsx, /setResolutionPendingCount/);
  assert.match(appJsx, /showEntityResolutionDrawer/);
  assert.match(appJsx, /resolutionSummary\?\.pending/);
  assert.match(appJsx, /const handleResolutionPendingCountChange = useCallback/);
  assert.match(appJsx, /const handleResolutionGraphMutation = useCallback/);
  assert.match(appJsx, /onPendingCountChange=\{handleResolutionPendingCountChange\}/);
  assert.match(appJsx, /onGraphMutation=\{handleResolutionGraphMutation\}/);
  assert.match(appJsx, /showEntityResolutionDrawer && s\.currentProjectId/);
  assert.match(appJsx, /key=\{s\.currentProjectId\}/);
  assert.match(appJsx, /useStore\.getState\(\)\.currentProjectId/);
  assert.doesNotMatch(appJsx, /pendingResolutionOverride/);
});
