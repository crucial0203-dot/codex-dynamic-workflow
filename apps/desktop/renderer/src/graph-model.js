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
