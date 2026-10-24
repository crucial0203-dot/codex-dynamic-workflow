import test from 'node:test';
import assert from 'node:assert/strict';
import { buildZCodeTimelineModel } from '../apps/desktop/renderer/src/zcode-timeline-model.js';
import { STATION_GAP, STATION_PITCH, STATION_WIDTH, stationX, timelineWidth } from '../apps/desktop/renderer/src/zcode-timeline-geometry.js';

const node = (id) => ({ id, title: id, status: 'waiting' });

test('linear DAG gets stable single-node stages and source-derived horizontal geometry', () => {
  const workflow = { nodes: [node('a'), node('b'), node('c')], edges: [['a', 'b'], ['b', 'c']] };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.deepEqual(model.columns.map((column) => column.nodes.map((item) => item.id)), [['a'], ['b'], ['c']]);
  assert.deepEqual(model.columns.map((column) => column.allNodeCount), [1, 1, 1]);
  assert.equal(model.hasCycle, false);
  assert.equal(STATION_WIDTH, 168);
  assert.equal(STATION_GAP, 24);
  assert.equal(STATION_PITCH, 192);
  assert.equal(stationX(2), 384);
  assert.equal(timelineWidth(3), 552);
});

test('independent branches share a stage and fan-in remains a later stage', () => {
  const workflow = {
    nodes: [node('plan'), node('law'), node('source'), node('join')],
    edges: [['plan', 'law'], ['plan', 'source'], ['law', 'join'], ['source', 'join']],
  };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.deepEqual(model.columns.map((column) => column.nodes.map((item) => item.id)), [['plan'], ['law', 'source'], ['join']]);
  assert.equal(model.columns[1].parallel, true);
  assert.equal(model.edges.filter((edge) => edge.target === 'join').length, 2);
});

test('15-node layered DAG preserves all branches and fan-in edges', () => {
  const ids = Array.from({ length: 15 }, (_, index) => `task-${index + 1}`);
  const workflow = {
    nodes: ids.map(node),
    edges: [
      ['task-1', 'task-2'], ['task-1', 'task-3'], ['task-1', 'task-4'],
      ['task-2', 'task-5'], ['task-3', 'task-5'], ['task-3', 'task-6'], ['task-4', 'task-6'],
      ['task-5', 'task-7'], ['task-6', 'task-7'], ['task-5', 'task-8'], ['task-6', 'task-9'],
      ['task-7', 'task-10'], ['task-8', 'task-10'], ['task-9', 'task-10'],
      ['task-10', 'task-11'], ['task-10', 'task-12'], ['task-11', 'task-13'],
      ['task-12', 'task-13'], ['task-13', 'task-14'], ['task-13', 'task-15'],
    ],
  };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.equal(model.columns.flatMap((column) => column.nodes).length, 15);
  assert.ok(model.columns.some((column) => column.nodes.length >= 3));
  assert.ok(model.columns.every((column) => column.nodes.length > 0));
  assert.equal(model.edges.length, workflow.edges.length);
  assert.equal(model.hasCycle, false);
});

test('filter hides nodes without recomputing the authoritative topology', () => {
  const workflow = { nodes: [node('a'), node('b'), node('c')], edges: [['a', 'b'], ['b', 'c']] };
  const model = buildZCodeTimelineModel(workflow, [workflow.nodes[0], workflow.nodes[2]]);
  assert.equal(model.columns.length, 3);
  assert.deepEqual(model.columns.map((column) => column.nodes.map((item) => item.id)), [['a'], [], ['c']]);
  assert.deepEqual(model.columns.map((column) => column.allNodeCount), [1, 1, 1]);
  assert.equal(model.columns[1].nodes.length, 0, 'filtered stage remains represented but is not counted as visible');
  assert.deepEqual(model.edges.map((edge) => [edge.source, edge.target]), [['a', 'b'], ['b', 'c']]);
  assert.deepEqual([...model.position.keys()], ['a', 'c']);
});

test('malformed cyclic topology is surfaced rather than ordered as executable work', () => {
  const workflow = { nodes: [node('a'), node('b')], edges: [['a', 'b'], ['b', 'a']] };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.equal(model.hasCycle, true);
  assert.equal(model.columns.length, 2);
});

test('50-node workflow retains exact order and dependency counts under filtering', () => {
  const nodes = Array.from({ length: 50 }, (_, index) => node(`n-${index + 1}`));
  const edges = nodes.slice(1).map((item, index) => [nodes[index].id, item.id]);
  edges.push(['n-1', 'n-20'], ['n-20', 'n-50']);
  const workflow = { nodes, edges };
  const visible = nodes.filter((_, index) => index % 2 === 0);
  const model = buildZCodeTimelineModel(workflow, visible);
  assert.equal(model.hasCycle, false);
  assert.equal(model.width, 50);
  assert.equal(model.nodes.length, 25);
  assert.equal(model.edges.length, 51);
  assert.equal(model.nodeOrder.get('n-50'), 50);
  assert.equal(model.nodeById.get('n-50'), nodes[49]);
  assert.equal(model.incomingCount.get('n-20'), 2);
  assert.equal(model.outgoingCount.get('n-20'), 2);
  assert.equal(model.position.has('n-50'), false);
  assert.equal(model.incomingCount.get('n-50'), 2);
});

test('parallel 50-node stage preserves all visible rows and indexed dependency counts', () => {
  const nodes = [node('start'), ...Array.from({ length: 48 }, (_, index) => node(`worker-${index}`)), node('join')];
  const edges = nodes.slice(1, -1).flatMap((item) => [['start', item.id], [item.id, 'join']]);
  const model = buildZCodeTimelineModel({ nodes, edges }, nodes);
  assert.equal(model.columns.length, 3);
  assert.equal(model.maxRows, 48);
  assert.equal(model.columns[1].parallel, true);
  assert.equal(model.incomingCount.get('join'), 48);
  assert.equal(model.outgoingCount.get('start'), 48);
});
