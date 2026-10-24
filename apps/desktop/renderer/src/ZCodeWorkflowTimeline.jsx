import React, { useMemo } from 'react';
import { buildZCodeTimelineModel } from './zcode-timeline-model.js';
import { STATION_WIDTH, STATION_PITCH, stationX, timelineWidth } from './zcode-timeline-geometry.js';
import { ZCodeTimelineNode } from './ZCodeTimelineNode.jsx';

const CARD_TOP = 58;
const CARD_HEIGHT = 106;
const ROW_PITCH = 120;

function edgePath(source, target) {
  const startX = stationX(source.column) + STATION_WIDTH;
  const endX = stationX(target.column);
  const startY = CARD_TOP + source.row * ROW_PITCH + CARD_HEIGHT / 2;
  const endY = CARD_TOP + target.row * ROW_PITCH + CARD_HEIGHT / 2;
  const bend = Math.max(14, Math.min(64, (endX - startX) * 0.52));
  return `M ${startX} ${startY} C ${startX + bend} ${startY}, ${endX - bend} ${endY}, ${endX} ${endY}`;
}

export function ZCodeWorkflowTimeline({ workflow, summaryText, visibleNodes, selectedId, onSelect, statusOf }) {
  const model = useMemo(() => buildZCodeTimelineModel(workflow, visibleNodes), [workflow, visibleNodes]);
  const complete = workflow.nodes.filter((node) => ['completed', 'accepted'].includes(statusOf(node).category)).length;
  const progress = workflow.nodes.length ? Math.round((complete / workflow.nodes.length) * 100) : 0;
  const height = Math.max(202, CARD_TOP + Math.max(1, model.maxRows) * ROW_PITCH + 30);
  const width = Math.max(timelineWidth(model.columns.length), STATION_PITCH);
  const visibleEdges = model.edges.filter((edge) => model.position.has(edge.source) && model.position.has(edge.target));

  return (
    <section className="timeline-panel" aria-label="工作流时间线" data-testid="zcode-workflow-timeline">
      <div className="canvas-heading">
        <div><div className="eyebrow">执行概览</div><h2>{workflow.title || '未命名工作流'}</h2><p>{summaryText}</p></div>
        <div className="progress-box"><div><strong>{progress}%</strong><span>任务完成度</span></div><div className="progress-track"><i style={{ width: `${progress}%` }} /></div><small>{complete} / {workflow.nodes.length} 个节点已完成</small></div>
      </div>
      <div className="timeline-scroll" tabIndex={0} role="region" aria-label="工作流时间线，可横向与纵向滚动查看所有阶段和并行任务">
        {!model.nodes.length ? <div className="empty-state"><strong>没有符合筛选条件的节点</strong><p>清除状态筛选即可查看完整时间线。</p></div> : (
          <div className="zcode-timeline-map" style={{ width, height }} data-columns={model.columns.length} data-cycle={model.hasCycle ? 'true' : 'false'}>
            <svg className="zcode-timeline-edges" width={width} height={height} aria-hidden="true">
              <defs><marker id="zcode-timeline-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 8 4 L 0 8 z" /></marker></defs>
              {visibleEdges.map((edge) => {
                const source = model.position.get(edge.source);
                const target = model.position.get(edge.target);
                const sourceNode = model.nodeById.get(edge.source);
                const status = statusOf(sourceNode);
                return <path key={`${edge.source}->${edge.target}`} d={edgePath(source, target)} className={`zcode-timeline-edge tone-${status.tone}`} markerEnd="url(#zcode-timeline-arrow)" data-edge={`${edge.source}->${edge.target}`} />;
              })}
            </svg>
            {model.columns.map((column) => (
              <div className={`zcode-timeline-column${column.parallel ? ' is-parallel' : ''}`} key={column.index} style={{ left: stationX(column.index), width: STATION_WIDTH }}>
                <div className="zcode-column-head"><span className="zcode-column-index">{String(column.index + 1).padStart(2, '0')}</span><span>执行阶段</span>{column.allNodeCount > 1 && <span className="zcode-parallel-count">{column.nodes.length === column.allNodeCount ? `并行 ×${column.allNodeCount}` : `并行 ${column.nodes.length}/${column.allNodeCount}`}</span>}</div>
                {column.nodes.map((node, row) => {
                  const order = model.nodeOrder.get(node.id);
                  const incoming = model.incomingCount.get(node.id);
                  const outgoing = model.outgoingCount.get(node.id);
                  return <div className="zcode-node-position" key={node.id} style={{ top: CARD_TOP + row * ROW_PITCH }}>
                    <ZCodeTimelineNode node={node} order={order} status={statusOf(node)} selected={selectedId === node.id} incomingCount={incoming} outgoingCount={outgoing} onSelect={onSelect} />
                  </div>;
                })}
              </div>
            ))}
            {model.hasCycle && <div className="zcode-timeline-warning" role="status">依赖关系存在环；当前按原始节点顺序显示，状态面板不会推断可执行顺序。</div>}
          </div>
        )}
      </div>
      <div className="timeline-foot"><span>并行分组与连线来自当前快照 · 大型流程可双向滚动{visibleNodes.length !== workflow.nodes.length ? ` · 当前显示 ${visibleNodes.length}/${workflow.nodes.length} 节点` : ''}</span><span>{workflow.revision != null ? `状态版本 ${workflow.revision}` : '状态版本未知'} · 计划版本 {workflow.planVersion ?? '未知'}</span></div>
    </section>
  );
}
