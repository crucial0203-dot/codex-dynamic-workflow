/*
 * Adapted from zai-org/ZCode packages/ui/src/components/workflow-timeline/timeline-geometry.ts
 * at 3c5b227649371507ddc4eb46ac5133afe6db1cab (Apache-2.0).
 * The horizontal station pitch and pure coordinate helpers are retained; V5-specific
 * band/arc geometry stays in its own read-only DAG adapter.
 */
export const STATION_WIDTH = 168;
export const STATION_GAP = 24;
export const STATION_PITCH = STATION_WIDTH + STATION_GAP;

export function timelineWidth(count, inset = 0) {
  return count === 0 ? 0 : (count - 1) * STATION_PITCH + STATION_WIDTH + inset;
}

export function stationX(index, inset = 0) {
  return index * STATION_PITCH + inset;
}
