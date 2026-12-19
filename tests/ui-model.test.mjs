import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { assertBoundRun, dependencyReadiness, filterNodes, localizedDateTime, localizedEventLabel, localizedSnapshotStatus, localizedSummary, projectGateStatus, snapshotFreshness, statusOf, summarizeNodes } from '../apps/desktop/renderer/src/status-model.js';
import { elkInput, graphTopology } from '../apps/desktop/renderer/src/graph-model.js';
import { clearLayoutCacheForTest, layoutGraph } from '../apps/desktop/renderer/src/layout-service.js';
import { shouldFitInitialViewport } from '../apps/desktop/renderer/src/viewport-policy.js';

test('preserves exceptional states instead of presenting them as ordinary execution', () => {
  assert.equal(statusOf({ status: 'unknown' }).category, 'unknown');
  assert.equal(statusOf({ status: 'reconciling' }).category, 'reconciling');
  assert.equal(statusOf({ status: 'cancelled' }).category, 'cancelled');
  assert.equal(statusOf({ status: 'needs_user_input' }).category, 'needs_input');
  assert.equal(statusOf({ status: 'new_unrecognized_state' }).category, 'unknown');
  assert.equal(statusOf({ status: 'ready', rawStatus: '就绪' }).label, '就绪');
  assert.equal(statusOf({ status: 'waiting_dependencies', rawStatus: '等待依赖' }).label, '等待依赖');
  assert.equal(statusOf({ status: 'rework', rawStatus: '返工中' }).label, '返工待执行');
});

test('summaries and filters stay derived from the current read-only snapshot', () => {
  const nodes = [
    { status: 'completed' }, { status: 'accepted' }, { status: 'running' },
    { status: 'claimed' }, { status: 'pending' }, { status: 'failed' },
    { status: 'needs_user_input' }, { status: 'unknown' }
  ];
  const summary = summarizeNodes(nodes);
  assert.equal(summary.all, 8);
  assert.equal(summary.completed, 1);
  assert.equal(summary.accepted, 1);
  assert.equal(summary.attention, 2);
  assert.equal(filterNodes(nodes, 'running').length, 2);
  assert.equal(filterNodes(nodes, 'finished').length, 2);
  assert.equal(filterNodes(nodes, 'attention').length, 3);
});

test('the view contract requires an exact run binding and rejects mismatches', () => {
  assert.equal(assertBoundRun({ run_id: 'run-7' }, 'run-7'), true);
  assert.throws(() => assertBoundRun({ runId: 'run-8' }, 'run-7'), /run_id/);
  assert.throws(() => assertBoundRun({ runId: 'run-7' }, ''), /缺少 run_id/);
});

test('a V4.2 DOCX node is not displayed as ready without a passing run-bound prebuild gate', () => {
  const base = { runId: 'run-1', nodes: [{ id: 'DOCX', stage: 'v42_docx', rawStatus: '就绪' }] };
  assert.equal(statusOf(projectGateStatus(base).nodes[0]).category, 'blocked');
  const blocked = projectGateStatus({ ...base, checkpoint: { operator_summary: JSON.stringify({
    schema: 'v42_gate_status.v1', run_id: 'run-1', phase: 'prebuild', passed: false, gate_status: 'BLOCKED'
  }) } });
  assert.equal(statusOf(blocked.nodes[0]).label, 'V4.2 门禁阻断');
  const passed = projectGateStatus({ ...base, checkpoint: { operator_summary: JSON.stringify({
    schema: 'v42_gate_status.v1', run_id: 'run-1', phase: 'prebuild', passed: true, gate_status: 'PASSED'
  }) } });
  assert.equal(statusOf(passed.nodes[0]).label, '就绪');
  const wrongRun = projectGateStatus({ ...base, checkpoint: { operator_summary: JSON.stringify({
    schema: 'v42_gate_status.v1', run_id: 'other-run', phase: 'prebuild', passed: true, gate_status: 'PASSED'
  }) } });
  assert.equal(statusOf(wrongRun.nodes[0]).category, 'blocked');
});

test('summaries and Controller event labels are localized without inventing status', () => {
  assert.equal(localizedSummary({ revision: 12, nodes: [{ status: 'completed' }, { status: 'running' }] }), '状态版本 12 · 1/2 个节点已完成');
  assert.equal(localizedEventLabel('agent_link · accepted'), '关联 Agent · 通过');
  assert.equal(localizedEventLabel('dependency_unlocked · accepted'), '依赖已解锁 · 通过');
  assert.match(localizedEventLabel({ action: 'claim', at: '2026-10-23T00:00:00Z' }), /^认领 · 2026/);
  assert.equal(localizedSnapshotStatus('published'), '已发布');
  assert.equal(localizedSnapshotStatus('lagging:OSError'), '发布滞后');
  assert.equal(localizedDateTime('2026-10-23T21:01:02Z'), '2026/10/24 05:01:02');
  assert.equal(localizedDateTime('not-a-date'), '时间格式未知');
});

test('active workbench only reads /view and has no state or approval write route', async () => {
  const source = await readFile(new URL('../apps/desktop/renderer/src/Workbench.jsx', import.meta.url), 'utf8');
  assert.match(source, /fetch\('\/view'/);
  assert.doesNotMatch(source, /fetch\([^\n]*(method\s*:\s*['"]POST|\/command|\/interaction|\/plan-approval)/i);
  assert.doesNotMatch(source, /state\.json|writeFile|createWriteStream/);
});

test('layout identity changes only for run, plan or graph shape', () => {
  const base = { runId: 'run-1', planVersion: 1, revision: 1, nodes: [{ id: 'a', status: 'waiting' }, { id: 'b', status: 'waiting' }], edges: [['a', 'b']] };
  const first = graphTopology(base, base.nodes);
  const revisionOnly = { ...base, revision: 2, nodes: base.nodes.map(node => ({ ...node, status: 'completed' })) };
  assert.equal(graphTopology(revisionOnly, revisionOnly.nodes).key, first.key);
  assert.notEqual(graphTopology({ ...base, planVersion: 2 }, base.nodes).key, first.key);
  assert.notEqual(graphTopology({ ...base, edges: [] }, base.nodes).key, first.key);
  assert.notEqual(graphTopology({ ...base, runId: 'run-2' }, base.nodes).key, first.key);
  assert.equal(elkInput(first).children.length, 2);
});

test('layout runs once for concurrent viewers and zero times for status-only revisions', async () => {
  clearLayoutCacheForTest();
  let calls = 0;
  const engineFactory = () => ({ layout: async input => { calls += 1; return { children: input.children }; } });
  const workflow = { runId: 'run-1', planVersion: 1, revision: 1, nodes: [{ id: 'a', status: 'ready' }, { id: 'b', status: 'waiting_dependencies' }], edges: [['a', 'b']] };
  const first = graphTopology(workflow, workflow.nodes);
  const [one, two] = await Promise.all([layoutGraph(first, engineFactory), layoutGraph(first, engineFactory)]);
  assert.equal(one, two);
  assert.equal(calls, 1);
  const refreshed = { ...workflow, revision: 9, nodes: workflow.nodes.map(node => ({ ...node, status: 'completed' })) };
  await layoutGraph(graphTopology(refreshed, refreshed.nodes), engineFactory);
  assert.equal(calls, 1);
  await layoutGraph(graphTopology({ ...refreshed, planVersion: 2 }, refreshed.nodes), engineFactory);
  assert.equal(calls, 2);
});

test('automatic fit is one-time; later topology and filter layouts preserve the viewport', async () => {
  clearLayoutCacheForTest();
  let layoutCalls = 0;
  let fitCalls = 0;
  let didInitialFit = false;
  const engineFactory = () => ({ layout: async input => { layoutCalls += 1; return { children: input.children }; } });
  const workflow = { runId: 'viewport-run', planVersion: 1, revision: 1, nodes: [{ id: 'a' }, { id: 'b' }, { id: 'c' }], edges: [['a', 'b'], ['b', 'c']] };
  const maybeFit = () => {
    if (shouldFitInitialViewport(didInitialFit)) { fitCalls += 1; didInitialFit = true; }
  };

  await layoutGraph(graphTopology(workflow, workflow.nodes), engineFactory);
  maybeFit(); // first opening of the DAG
  await layoutGraph(graphTopology({ ...workflow, revision: 2 }, workflow.nodes), engineFactory);
  maybeFit(); // ordinary status polling
  await layoutGraph(graphTopology(workflow, workflow.nodes.slice(1)), engineFactory);
  maybeFit(); // a status filter changes the visible topology
  await layoutGraph(graphTopology({ ...workflow, planVersion: 2 }, workflow.nodes), engineFactory);
  maybeFit(); // a new plan is laid out, but the user's viewport stays put

  assert.equal(layoutCalls, 3, 'status-only refresh reuses the layout; filter and plan topology recalculate');
  assert.equal(fitCalls, 1, 'only first DAG opening automatically frames the graph');
  assert.equal(shouldFitInitialViewport(true), false);
});

test('GraphCanvas preserves viewport changes except for explicit focus-scope actions', async () => {
  const source = await readFile(new URL('../apps/desktop/renderer/src/Workbench.jsx', import.meta.url), 'utf8');
  assert.match(source, /if \(shouldFitInitialViewport\(initialFitDone\) \|\| fitScopeAfterLayout\.current\)/);
  assert.match(source, /onInitialFit\(\);/);
  assert.match(source, /fitView\(\{ padding: 0\.16, duration: 220 \}\)/);
  assert.match(source, /fitScopeAfterLayout\.current = false;/);
});

test('fan-in readiness explains accepted, waiting and uncertain prerequisites without dispatch', () => {
  const workflow = { nodes: [
    { id: 'a', title: '资料', rawStatus: '已完成' },
    { id: 'b', title: '核验', rawStatus: 'unknown' },
    { id: 'join', dependsOn: ['a', 'b'] }
  ] };
  const report = dependencyReadiness(workflow, workflow.nodes[2]);
  assert.equal(report.allSatisfied, false);
  assert.deepEqual(report.dependencies.map(item => item.state), ['satisfied', 'uncertain']);
  assert.equal(report.missing[0].id, 'b');
  workflow.nodes[1].rawStatus = '已完成';
  assert.equal(dependencyReadiness(workflow, workflow.nodes[2]).allSatisfied, true);
});

test('active stale snapshot is not described as live Agent execution', () => {
  const old = new Date(Date.now() - 65_000).toISOString();
  assert.equal(snapshotFreshness({ freshness: 'confirmed_sync', updated: old, nodes: [{ rawStatus: '进行中' }] }).key, 'stale');
  assert.equal(snapshotFreshness({ freshness: 'snapshot_lagging', updated: old, nodes: [{ rawStatus: '进行中' }] }).key, 'unknown');
  assert.equal(snapshotFreshness({ freshness: 'confirmed_sync', updated: old, nodes: [{ rawStatus: '已完成' }] }).key, 'fresh');
  assert.equal(snapshotFreshness({ freshness: 'confirmed_sync', nodes: [{ rawStatus: '进行中' }] }).key, 'unknown');
});

test('source build drift is not displayed as an executable workflow', () => {
  const view = { freshness: 'confirmed_sync', buildStatus: 'mismatch', executionReady: false,
    nodes: [{ rawStatus: '就绪' }] };
  assert.deepEqual(snapshotFreshness(view), {
    key: 'unknown', label: 'Controller 代码版本不匹配，工作流执行未验证'
  });
});

test('light theme styles cover the document canvas and disconnected screen', async () => {
  const css = await readFile(new URL('../apps/desktop/renderer/src/v5.css', import.meta.url), 'utf8');
  assert.match(css, /html\[data-theme="light"\] body\{background:#f2f4f8\}/);
  assert.match(css, /html\[data-theme="light"\]\{color-scheme:light;background:#f2f4f8\}/);
  assert.match(css, /html\[data-theme="dark"\]\{color-scheme:dark;background:#10131a\}/);
  assert.match(css, /\.connection-screen\[data-theme="light"\]\{color-scheme:light;/);
  assert.doesNotMatch(css, /\}\\n\.app-shell\[data-theme="light"\]/);
});

test('Windows stop wrapper delegates to verified launcher without killing PIDs', async () => {
  const source = await readFile(new URL('../Stop-Workflow.ps1', import.meta.url), 'utf8');
  assert.match(source, /workflow_launcher\.py/);
  assert.match(source, /stop --run-dir/);
  const executableLines = source.split(/\r?\n/).filter(line => !/^\s*#/.test(line)).join('\n');
  assert.doesNotMatch(executableLines, /\bStop-Process\b|\bGetRelativePath\s*\(/);
});

test('uncertain and failed prerequisites never unlock a dependency join', () => {
  const join = { id: 'merge', dependsOn: ['a', 'b'] };
  const workflow = { nodes: [
    { id: 'a', rawStatus: '已完成' },
    { id: 'b', rawStatus: 'unknown' },
    join
  ] };
  for (const [rawStatus, state] of [
    ['unknown', 'uncertain'],
    ['reconciling', 'uncertain'],
    ['failed', 'failed'],
    ['blocked', 'failed'],
    ['cancelled', 'failed'],
    ['等待依赖', 'waiting']
  ]) {
    workflow.nodes[1].rawStatus = rawStatus;
    const readiness = dependencyReadiness(workflow, join);
    assert.equal(readiness.allSatisfied, false, rawStatus);
    assert.equal(readiness.missing.length, 1, rawStatus);
    assert.equal(readiness.missing[0].state, state, rawStatus);
  }
  workflow.nodes[1].rawStatus = '已完成';
  assert.equal(dependencyReadiness(workflow, join).allSatisfied, true);
});

test('a stale or future-dated active snapshot cannot be labeled fresh', () => {
  const now = Date.parse('2026-10-25T00:00:00Z');
  const active = { freshness: 'confirmed_sync', nodes: [{ rawStatus: '进行中' }] };
  assert.equal(snapshotFreshness({ ...active, updated: '2026-10-24T23:58:59Z' }, now).key, 'stale');
  assert.equal(snapshotFreshness({ ...active, updated: '2026-10-25T00:01:01Z' }, now).key, 'unknown');
  assert.equal(snapshotFreshness({ ...active, updated: '2026-10-24T23:59:59Z' }, now).key, 'fresh');
  assert.equal(snapshotFreshness({ ...active, freshness: 'snapshot_lagging', updated: '2026-10-24T23:59:59Z' }, now).key, 'unknown');
});

test('node inspector shows persisted plan role and description without inventing missing fields', async () => {
  const source = await readFile(new URL('../apps/desktop/renderer/src/Workbench.jsx', import.meta.url), 'utf8');
  assert.match(source, /data\.role \|\| '角色未记录'/);
  assert.match(source, /task\.role \|\| '未记录'/);
  assert.match(source, /task\.detail \|\| '计划未记录任务说明。'/);
  assert.match(source, /task\.stage \|\| '未记录'/);
});
