import test from 'node:test';
import assert from 'node:assert/strict';
import { buildZCodeTimelineModel } from '../apps/desktop/renderer/src/zcode-timeline-model.js';
import { STATION_GAP, STATION_PITCH, STATION_WIDTH, stationX, timelineWidth } from '../apps/desktop/renderer/src/zcode-timeline-geometry.js';

const node = (id) => ({ id, title: id, status: 'waiting' });

test('linear DAG gets stable single-node stages and source-derived horizontal geometry', () => {
  const workflow = { nodes: [node('a'), node('b'), node('c')], edges: [['a', 'b'], ['b', 'c']] };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.deepEqual(model.columns.map((column) => column.nodes.map((item) => item.id)), [['a'], ['b'], ['c']]);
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
  assert.deepEqual(model.edges.map((edge) => [edge.source, edge.target]), [['a', 'b'], ['b', 'c']]);
  assert.deepEqual([...model.position.keys()], ['a', 'c']);
});

test('malformed cyclic topology is surfaced rather than ordered as executable work', () => {
  const workflow = { nodes: [node('a'), node('b')], edges: [['a', 'b'], ['b', 'a']] };
  const model = buildZCodeTimelineModel(workflow, workflow.nodes);
  assert.equal(model.hasCycle, true);
  assert.equal(model.columns.length, 2);
});
