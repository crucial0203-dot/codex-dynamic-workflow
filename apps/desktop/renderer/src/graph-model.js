const NODE_WIDTH = 246;
const NODE_HEIGHT = 126;

// Only graph identity and dimensions belong in the layout key. Status, revision,
// selection and Agent records update the cards without moving the viewport.
export function graphTopology(workflow, visibleNodes) {
  const nodes = visibleNodes.map(node => ({ id: node.id, width: NODE_WIDTH, height: NODE_HEIGHT }));
  const ids = new Set(nodes.map(node => node.id));
  const edges = (workflow.edges || [])
    .filter(([source, target]) => ids.has(source) && ids.has(target))
    .map(([source, target]) => [source, target]);
  const key = JSON.stringify({
    runId: workflow.runId,
    planVersion: workflow.planVersion,
    nodes,
    edges: [...edges].sort(([as, at], [bs, bt]) => `${as}\u0000${at}`.localeCompare(`${bs}\u0000${bt}`))
  });
  return { key, nodes, edges };
}

// Build a readable local subgraph around the selected node without changing
// the authoritative workflow or the React Flow viewport state model.
export function graphFocusNodes(workflow, visibleNodes, selectedId, mode = 'overview') {
  if (mode === 'overview' || !selectedId) return visibleNodes;
  const available = new Set(visibleNodes.map(node => node.id));
  if (!available.has(selectedId)) return visibleNodes;
  const parents = new Map([...available].map(id => [id, []]));
  const children = new Map([...available].map(id => [id, []]));
  for (const [source, target] of workflow.edges || []) {
    if (!available.has(source) || !available.has(target)) continue;
    children.get(source).push(target);
    parents.get(target).push(source);
  }

  const walk = (adjacency, start) => {
    const found = new Set([start]);
    const queue = [start];
    while (queue.length) {
      for (const next of adjacency.get(queue.shift()) || []) {
        if (found.has(next)) continue;
        found.add(next);
        queue.push(next);
      }
    }
    return found;
  };

  let included;
  if (mode === 'upstream') included = walk(parents, selectedId);
  else if (mode === 'downstream') included = walk(children, selectedId);
  else if (mode === 'focus') {
    included = new Set([selectedId, ...(parents.get(selectedId) || []), ...(children.get(selectedId) || [])]);
  } else return visibleNodes;
  return visibleNodes.filter(node => included.has(node.id));
}

export function elkInput(topology) {
  return {
    id: 'workflow-root',
    layoutOptions: {
      'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '44', 'elk.layered.spacing.nodeNodeBetweenLayers': '82',
      'elk.layered.spacing.edgeNodeBetweenLayers': '24', 'elk.padding': '[top=32,left=36,bottom=32,right=36]'
    },
    children: topology.nodes,
    edges: topology.edges.map(([source, target], index) => ({
      id: `edge-${index}-${source}-${target}`, sources: [source], targets: [target]
    }))
  };
}
