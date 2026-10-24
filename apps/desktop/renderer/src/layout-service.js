import { elkInput } from './graph-model.js';

const cache = new Map();

async function createElk() {
  const { default: ELK } = await import('elkjs/lib/elk.bundled.js');
  return new ELK();
}

export function layoutGraph(topology, engineFactory = createElk) {
  const existing = cache.get(topology.key);
  if (existing) return existing;
  // Publish the pending promise before importing ELK. StrictMode and two
  // concurrent viewers of one topology now share the same layout call.
  const pending = Promise.resolve().then(engineFactory)
    .then(engine => engine.layout(elkInput(topology)))
    .catch(error => {
      if (cache.get(topology.key) === pending) cache.delete(topology.key);
      throw error;
    });
  cache.set(topology.key, pending);
  if (cache.size > 12) cache.delete(cache.keys().next().value);
  return pending;
}

export function clearLayoutCacheForTest() {
  cache.clear();
}
