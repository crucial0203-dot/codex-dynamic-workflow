/*
 * V5 adapter modeled on zai-org/ZCode packages/ui/src/components/workflow-timeline/timeline-model.ts
 * at 3c5b227649371507ddc4eb46ac5133afe6db1cab (Apache-2.0).
 * This is a V5-specific projection of the authoritative read-only snapshot model;
 * it never creates status, Agent identity, progress, or dependency edges.
 */
export function buildZCodeTimelineModel(workflow, visibleNodes = workflow?.nodes ?? []) {
  const nodes = Array.isArray(workflow?.nodes) ? workflow.nodes : [];
  const shownIds = new Set((Array.isArray(visibleNodes) ? visibleNodes : []).map((node) => node.id));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const originalIndex = new Map(nodes.map((node, index) => [node.id, index]));
  const edges = (workflow?.edges ?? [])
    .filter((edge) => Array.isArray(edge) && edge.length >= 2 && byId.has(edge[0]) && byId.has(edge[1]))
    .map(([source, target]) => ({ source, target }));
  const incoming = new Map(nodes.map((node) => [node.id, []]));
  const outgoing = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges) {
    incoming.get(edge.target).push(edge.source);
    outgoing.get(edge.source).push(edge.target);
  }

  // Stable topological layering: independent nodes share a column; every edge points
  // to a later layer. If a malformed/cyclic graph is received, preserve input order
  // and expose the cycle instead of drawing a fabricated DAG.
  const indegree = new Map(nodes.map((node) => [node.id, incoming.get(node.id).length]));
  const ready = nodes.filter((node) => indegree.get(node.id) === 0).map((node) => node.id);
  const level = new Map(nodes.map((node) => [node.id, 0]));
  let cursor = 0;
  let visited = 0;
  while (cursor < ready.length) {
    const id = ready[cursor++];
    visited += 1;
    for (const next of outgoing.get(id)) {
      level.set(next, Math.max(level.get(next), level.get(id) + 1));
      indegree.set(next, indegree.get(next) - 1);
      if (indegree.get(next) === 0) ready.push(next);
    }
  }

  const hasCycle = visited !== nodes.length;
  if (hasCycle) {
    nodes.forEach((node, index) => level.set(node.id, index));
  }
  const maxLevel = nodes.length ? Math.max(...level.values()) : -1;
  const columns = Array.from({ length: maxLevel + 1 }, (_, index) => ({ index, nodes: [], allNodeCount: 0 }));
  for (const node of nodes) {
    columns[level.get(node.id)].allNodeCount += 1;
    if (shownIds.has(node.id)) columns[level.get(node.id)].nodes.push(node);
  }
  for (const column of columns) {
    column.nodes.sort((a, b) => originalIndex.get(a.id) - originalIndex.get(b.id));
    column.parallel = column.nodes.length > 1;
  }
  const position = new Map();
  columns.forEach((column) => column.nodes.forEach((node, row) => position.set(node.id, { column: column.index, row })));

  const shownNodes = columns.flatMap((column) => column.nodes);
  return {
    columns,
    edges,
    // Precompute dependency counts once per snapshot so a large timeline does
    // not scan every edge separately for every visible station.
    incomingCount: new Map(nodes.map((node) => [node.id, incoming.get(node.id).length])),
    outgoingCount: new Map(nodes.map((node) => [node.id, outgoing.get(node.id).length])),
    nodeOrder: new Map(nodes.map((node, index) => [node.id, index + 1])),
    nodeById: byId,
    hasCycle,
    position,
    width: columns.length,
    maxRows: Math.max(0, ...columns.map((column) => column.nodes.length)),
    nodes: shownNodes,
  };
}
