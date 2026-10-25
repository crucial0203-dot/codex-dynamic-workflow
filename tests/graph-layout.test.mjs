import test from 'node:test';
import assert from 'node:assert/strict';
import ELK from 'elkjs/lib/elk.bundled.js';
import { elkInput, graphFocusNodes, graphTopology } from '../apps/desktop/renderer/src/graph-model.js';

const elk = new ELK();

test('DAG focus scopes keep the selected node with the requested topology context', () => {
  const workflow = {
    runId: 'focus', planVersion: 1,
    edges: [['start', 'left'], ['start', 'right'], ['left', 'merge'], ['right', 'merge'], ['merge', 'done'], ['unused', 'tail']]
  };
  const nodes = ['start', 'left', 'right', 'merge', 'done', 'unused', 'tail'].map(id => ({ id }));
  assert.deepEqual(graphFocusNodes(workflow, nodes, 'merge', 'focus').map(node => node.id), ['left', 'right', 'merge', 'done']);
  assert.deepEqual(graphFocusNodes(workflow, nodes, 'merge', 'upstream').map(node => node.id), ['start', 'left', 'right', 'merge']);
  assert.deepEqual(graphFocusNodes(workflow, nodes, 'merge', 'downstream').map(node => node.id), ['merge', 'done']);
  assert.equal(graphFocusNodes(workflow, nodes, 'merge', 'overview').length, nodes.length);
  assert.equal(graphFocusNodes(workflow, nodes, 'missing', 'upstream').length, nodes.length);
});

const fixtures = {
  linear: { nodes: ['a', 'b', 'c'], edges: [['a', 'b'], ['b', 'c']] },
  parallel: { nodes: ['plan', 'research', 'verify', 'merge'], edges: [['plan', 'research'], ['plan', 'verify'], ['research', 'merge'], ['verify', 'merge']] },
  complex: {
    nodes: Array.from({ length: 12 }, (_, index) => `n${index}`),
    edges: [['n0', 'n1'], ['n0', 'n2'], ['n1', 'n3'], ['n2', 'n3'], ['n3', 'n4'], ['n3', 'n5'], ['n4', 'n6'], ['n5', 'n6'], ['n6', 'n7'], ['n6', 'n8'], ['n7', 'n9'], ['n8', 'n9'], ['n9', 'n10'], ['n10', 'n11']]
  }
};

for (const [name, fixture] of Object.entries(fixtures)) {
  test(`${name} DAG receives distinct left-to-right ELK positions`, async () => {
    const workflow = { runId: name, planVersion: 1, edges: fixture.edges };
    const nodes = fixture.nodes.map(id => ({ id }));
    const result = await elk.layout(elkInput(graphTopology(workflow, nodes)));
    assert.equal(result.children.length, nodes.length);
    const byId = new Map(result.children.map(node => [node.id, node]));
    for (const [source, target] of fixture.edges) assert.ok(byId.get(source).x < byId.get(target).x, `${source} -> ${target}`);
    for (let i = 0; i < result.children.length; i++) {
      for (let j = i + 1; j < result.children.length; j++) {
        const a = result.children[i], b = result.children[j];
        assert.ok(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y, `${a.id} overlaps ${b.id}`);
      }
    }
  });
}
