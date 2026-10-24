import React from 'react';

/*
 * Presentation adaptation of the StationHead / WorkflowStationRow pattern in
 * zai-org/ZCode packages/ui/src/components/workflow-timeline/WorkflowTimelineStation.tsx
 * at 3c5b227649371507ddc4eb46ac5133afe6db1cab (Apache-2.0).
 * V5 supplies the snapshot-backed node/status/dependency fields; click remains a
 * read-only selection action. No ZCode protocol or execution code is included.
 */
export function ZCodeTimelineNode({ node, order, status, selected, incomingCount, outgoingCount, onSelect }) {
  const className = `zcode-timeline-node tone-${status.tone}${selected ? ' is-selected' : ''}`;
  return (
    <button
      type="button"
      className={className}
      data-node-id={node.id}
      data-status={node.rawStatus || node.status || 'unknown'}
      aria-pressed={selected}
      aria-label={`${node.title || '未命名节点'}，${status.label}`}
      title={node.title || '未命名节点'}
      onClick={() => onSelect(node.id)}
    >
      <span className="zcode-node-topline">
        <span className={`zcode-node-lamp tone-${status.tone}`} aria-hidden="true" />
        <span className="zcode-node-order">{String(order).padStart(2, '0')}</span>
        <span className={`zcode-node-state tone-${status.tone}`}>{status.label}</span>
      </span>
      <span className="zcode-node-name">{node.title || '未命名节点'}</span>
      <span className="zcode-node-meta">
        <span>{node.stage ? `${node.stage} · ${node.role || '角色未记录'}` : (node.role || '角色未记录')}</span>
        <span>{node.agentId ? `Agent ${String(node.agentId).slice(0, 8)}` : 'Agent 未记录'}</span>
      </span>
      <span className="zcode-node-links">
        <span>{incomingCount ? `${incomingCount} 项前置` : '无前置'}</span>
        <span>{outgoingCount ? `${outgoingCount} 项后续` : '终点'}</span>
      </span>
      {incomingCount > 1 && <span className="zcode-node-join">汇合 · {incomingCount} 项依赖</span>}
    </button>
  );
}
