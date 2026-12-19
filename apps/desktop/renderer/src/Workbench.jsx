import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Background, BackgroundVariant, Controls, Handle, MiniMap, Panel, Position, ReactFlow, ReactFlowProvider, useReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import './v5.css';
import { assertBoundRun, dependencyReadiness, filterNodes, localizedDateTime, localizedEventLabel, localizedSnapshotStatus, localizedSummary, projectGateStatus, snapshotFreshness, statusOf, summarizeNodes } from './status-model.js';
import { graphFocusNodes, graphTopology } from './graph-model.js';
import { layoutGraph } from './layout-service.js';
import { shouldFitInitialViewport } from './viewport-policy.js';
import { ZCodeWorkflowTimeline } from './ZCodeWorkflowTimeline.jsx';

const expectedRunId = new URLSearchParams(window.location.search).get('run_id') || '';
const POLL_MS = 2500;

const iconPaths = {
  flow: <><rect x="3" y="4" width="7" height="6" rx="2"/><rect x="14" y="14" width="7" height="6" rx="2"/><path d="M10 7h4a2 2 0 0 1 2 2v5"/><path d="M6.5 10v4a2 2 0 0 0 2 2H14"/></>,
  timeline: <><path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="10" cy="18" r="2"/></>,
  dag: <><rect x="3" y="4" width="6" height="5" rx="1.5"/><rect x="15" y="4" width="6" height="5" rx="1.5"/><rect x="9" y="15" width="6" height="5" rx="1.5"/><path d="M9 6.5h6M6 9v2.5a2 2 0 0 0 2 2h4m6-4v2.5a2 2 0 0 1-2 2h-1"/></>,
  refresh: <><path d="M20 7v5h-5"/><path d="M4.8 9a7.5 7.5 0 0 1 12.5-2L20 12M4 17v-5h5"/><path d="M19.2 15a7.5 7.5 0 0 1-12.5 2L4 12"/></>,
  sun: <><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/></>,
  moon: <path d="M20.8 14.2A8.6 8.6 0 0 1 9.8 3.2 8.7 8.7 0 1 0 20.8 14.2Z"/>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M15 4v16"/></>,
  close: <><path d="m6 6 12 12M18 6 6 18"/></>,
  copy: <><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></>,
  link: <><path d="M10 13a5 5 0 0 0 7.1 0l2-2A5 5 0 0 0 12 3.9l-1.1 1.1"/><path d="M14 11a5 5 0 0 0-7.1 0l-2 2A5 5 0 0 0 12 20.1l1.1-1.1"/></>,
  help: <><circle cx="12" cy="12" r="9"/><path d="M9.6 9a2.5 2.5 0 1 1 4.4 1.6c-1.1 1-2 1.4-2 3.1M12 17.2h.01"/></>,
  check: <path d="m5 12 4 4L19 6"/>,
  clock: <><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></>,
  chevron: <path d="m9 18 6-6-6-6"/>,
  fit: <><path d="M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2v-3"/><path d="M8 8h8v8H8z"/></>,
  plus: <path d="M12 5v14M5 12h14"/>,
  minus: <path d="M5 12h14"/>,
  list: <><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4" cy="6" r=".7"/><circle cx="4" cy="12" r=".7"/><circle cx="4" cy="18" r=".7"/></>,
  shield: <><path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z"/><path d="m9 12 2 2 4-4"/></>
};

function Icon({ name, size = 16, className = '' }) {
  return <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{iconPaths[name]}</svg>;
}

function useWorkflow() {
  const [view, setView] = useState(null);
  const [error, setError] = useState('');
  const [connected, setConnected] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [lastReadAt, setLastReadAt] = useState(null);
  const latestRequest = useRef(0);
  const highestRevision = useRef(null);

  const refresh = useCallback(async () => {
    const requestNumber = ++latestRequest.current;
    setRefreshing(true);
    try {
      assertBoundRun({ runId: expectedRunId }, expectedRunId);
      const response = await fetch('/view', { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } });
      const payload = await response.json();
      if (!response.ok || !payload?.ok) throw new Error(payload?.error?.message || `读取失败（HTTP ${response.status}）`);
      assertBoundRun(payload, expectedRunId);
      if (requestNumber !== latestRequest.current) return;
      if (!Number.isInteger(payload.revision) || payload.revision < 0) throw new Error('Controller 返回的 revision 无效，已清除快照。');
      if (highestRevision.current !== null && payload.revision < highestRevision.current) throw new Error('快照 revision 倒退，已清除旧画面并停止信任本次响应。');
      highestRevision.current = payload.revision;
      setView(projectGateStatus(payload));
      setError('');
      setConnected(true);
      setLastReadAt(new Date());
    } catch (caught) {
      if (requestNumber !== latestRequest.current) return;
      setView(null);
      setError(caught instanceof TypeError ? 'Controller 连接失败或已停止；旧快照已清除。'
        : caught instanceof Error ? caught.message : 'Controller 读取失败，已清除旧快照。');
      setConnected(false);
    } finally {
      if (requestNumber === latestRequest.current) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, POLL_MS);
    return () => { window.clearInterval(timer); latestRequest.current += 1; };
  }, [refresh]);

  return { view, error, connected, refreshing, lastReadAt, refresh };
}

function NodeCard({ data, selected }) {
  const status = statusOf(data);
  return <div className={`graph-node tone-${status.tone} ${selected ? 'is-selected' : ''}`} aria-label={`${data.title}，${status.label}`}>
    <Handle type="target" position={Position.Left} />
    <div className="graph-node-head"><span className="graph-node-role">{data.role || '角色未记录'}</span><span className={`state-indicator tone-${status.tone}`} /></div>
    <div className="graph-node-title">{data.title || '未命名节点'}</div>
    <div className="graph-node-foot"><span className={`status-text tone-${status.tone}`}>{status.label}</span><span className="attempt-count">{Number(data.attempts) > 0 ? `第 ${Number(data.attempts)} 次` : '尚未尝试'}</span></div>
    <Handle type="source" position={Position.Right} />
  </div>;
}

const workflowNodeTypes = { workflow: NodeCard };
const graphProOptions = { hideAttribution: false };
const graphFitOptions = { padding: 0.18, duration: 220 };

function GraphCanvas({ workflow, visibleNodes, selectedId, onSelect, initialFitDone, onInitialFit }) {
  const [layout, setLayout] = useState(null);
  const [layoutError, setLayoutError] = useState('');
  const [focusMode, setFocusMode] = useState('overview');
  const fitScopeAfterLayout = useRef(false);
  const { fitView } = useReactFlow();
  const graphNodes = useMemo(() => graphFocusNodes(workflow, visibleNodes, selectedId, focusMode), [workflow, visibleNodes, selectedId, focusMode]);
  const topology = graphTopology(workflow, graphNodes);
  const handleNodeClick = useCallback((_, node) => {
    if (focusMode !== 'overview') fitScopeAfterLayout.current = true;
    onSelect(node.id);
  }, [focusMode, onSelect]);
  const chooseFocus = useCallback(mode => {
    fitScopeAfterLayout.current = mode !== focusMode;
    setFocusMode(mode);
    if (mode === focusMode) window.setTimeout(() => fitView({ padding: 0.16, duration: 220 }), 30);
  }, [fitView, focusMode]);

  useEffect(() => {
    let alive = true;
    let fitTimer;
    if (!topology.nodes.length) { setLayout(null); setLayoutError(''); return () => { alive = false; }; }
    setLayoutError('');
    layoutGraph(topology).then(result => {
      if (!alive) return;
      setLayout({ key: topology.key, children: result.children || [] });
      if (shouldFitInitialViewport(initialFitDone) || fitScopeAfterLayout.current) {
        fitTimer = window.setTimeout(() => {
          if (!alive) return;
          fitView({ padding: focusMode === 'overview' ? 0.18 : 0.12, duration: 220 });
          fitScopeAfterLayout.current = false;
          if (!initialFitDone) onInitialFit();
        }, 70);
      }
    }).catch(() => { if (alive) { setLayout(null); setLayoutError('自动布局失败；可切回时间线查看节点。'); } });
    return () => { alive = false; window.clearTimeout(fitTimer); };
  }, [topology.key, fitView, focusMode, initialFitDone, onInitialFit]);

  const currentLayout = layout?.key === topology.key ? layout : null;
  const byId = new Map(workflow.nodes.map(node => [node.id, node]));
  const nodes = (currentLayout?.children || []).map(item => ({
    id: item.id, type: 'workflow', position: { x: item.x || 0, y: item.y || 0 }, width: item.width, height: item.height,
    data: byId.get(item.id), draggable: false, connectable: false, selectable: true
  }));
  const edges = topology.edges.map(([source, target], index) => {
    const related = !selectedId || source === selectedId || target === selectedId;
    return { id: `dependency-${index}-${source}-${target}`, source, target, type: 'smoothstep', animated: false,
      style: { stroke: related ? 'var(--edge)' : 'var(--edge-muted)', strokeWidth: related ? 1.8 : 1.1 },
      markerEnd: { type: 'arrowclosed', color: related ? 'var(--edge)' : 'var(--edge-muted)' } };
  });
  const themeRoot = document.querySelector('.app-shell');
  const themeVars = themeRoot ? window.getComputedStyle(themeRoot) : null;
  const minimapNodeColor = node => {
    const tone = statusOf(node.data).tone;
    const token = ({ success: 'green', active: 'blue', danger: 'red', warning: 'amber' })[tone] || 'faint';
    return themeVars?.getPropertyValue(`--${token}`).trim() || '#626d80';
  };
  const minimapMask = themeRoot?.dataset.theme === 'light' ? 'rgba(242,244,248,.72)' : 'rgba(16,19,26,.72)';
  const selectedNode = selectedId ? byId.get(selectedId) : null;
  const selectedStatus = selectedNode ? statusOf(selectedNode) : null;

  return <div className="graph-wrap" data-focus-mode={focusMode}>
    {visibleNodes.length ? <ReactFlow nodes={nodes} edges={edges} nodeTypes={workflowNodeTypes} onNodeClick={handleNodeClick}
      nodesDraggable={false} nodesConnectable={false} elementsSelectable minZoom={0.18} maxZoom={1.45} proOptions={graphProOptions}>
      <Background variant={BackgroundVariant.Dots} gap={24} size={1} color="var(--grid)"/>
      <Controls position="bottom-left" showInteractive={false} fitViewOptions={graphFitOptions} aria-label="画布控制"/>
      {focusMode === 'overview' && <MiniMap width={148} height={92} position="bottom-right" pannable zoomable nodeColor={minimapNodeColor} nodeStrokeColor="var(--line-strong)"
        bgColor="var(--surface-2)" nodeBorderRadius={5} maskColor={minimapMask} maskStrokeColor="var(--line-strong)" ariaLabel="工作流缩略图"/>}
      <Panel position="top-left" className="graph-selection-panel" aria-live="polite">
        <span className="graph-selection-kicker">{selectedNode ? '当前节点' : '拓扑概览'}</span>
        <strong>{selectedNode?.title || `${visibleNodes.length} 个节点 · ${topology.edges.length} 条依赖`}</strong>
        {selectedStatus && <span className={`graph-selection-status tone-${selectedStatus.tone}`}>{selectedStatus.label}</span>}
      </Panel>
      <Panel position="top-right" className="graph-focus-controls" aria-label="DAG 视图范围">
        <div className="graph-focus-caption"><strong>{({ overview: '全流程总览', focus: '节点邻域', upstream: '完整上游', downstream: '完整下游' })[focusMode]}</strong><span>{nodes.length} / {visibleNodes.length} 个可见节点</span></div>
        <div className="graph-focus-actions">
          <button type="button" aria-pressed={focusMode === 'overview'} onClick={() => chooseFocus('overview')}>返回总览</button>
          {selectedId && <>
            <button type="button" aria-pressed={focusMode === 'focus'} onClick={() => chooseFocus('focus')}>聚焦选中节点</button>
            <button type="button" aria-pressed={focusMode === 'upstream'} onClick={() => chooseFocus('upstream')}>查看上游</button>
            <button type="button" aria-pressed={focusMode === 'downstream'} onClick={() => chooseFocus('downstream')}>查看下游</button>
          </>}
        </div>
      </Panel>
    </ReactFlow> : <EmptyState title="没有符合筛选条件的节点" detail="更改状态筛选即可查看其他节点。"/>}
    {layoutError && <div className="graph-error" role="alert">{layoutError}</div>}
  </div>;
}

function Timeline({ workflow, summaryText, visibleNodes, selectedId, onSelect }) {
  return <ZCodeWorkflowTimeline workflow={workflow} summaryText={summaryText} visibleNodes={visibleNodes} selectedId={selectedId} onSelect={onSelect} statusOf={statusOf}/>;
}

function EmptyState({ title, detail }) {
  return <div className="empty-state"><span className="empty-mark"><Icon name="flow" size={19}/></span><strong>{title}</strong><p>{detail}</p></div>;
}

function CopyValue({ label, value, onCopy }) {
  if (value == null || value === '') return <span className="muted">暂无记录</span>;
  return <div className="copy-value"><code title={String(value)}>{String(value)}</code><button type="button" title={`复制${label}`} aria-label={`复制${label}`} onClick={() => onCopy(String(value), label)}><Icon name="copy" size={14}/></button></div>;
}

function ValueBlock({ value }) {
  if (value == null || value === '') return <div className="value-block empty-value">暂无记录</div>;
  if (Array.isArray(value)) return <div className="value-block">{value.map((item, index) => <div key={index}>{typeof item === 'string' ? item : JSON.stringify(item)}</div>)}</div>;
  if (typeof value === 'object') return <pre className="value-block value-json">{JSON.stringify(value, null, 2)}</pre>;
  return <div className="value-block">{String(value)}</div>;
}

function Inspector({ task, workflow, onClose, onJump, onCopy }) {
  if (!task) return null;
  const status = statusOf(task);
  const incoming = (workflow.edges || []).filter(([, target]) => target === task.id).map(([source]) => workflow.nodes.find(node => node.id === source)).filter(Boolean);
  const outgoing = (workflow.edges || []).filter(([source]) => source === task.id).map(([, target]) => workflow.nodes.find(node => node.id === target)).filter(Boolean);
  const events = Array.isArray(task.events) ? task.events : [];
  const evidence = task.evidence ?? task.acceptanceEvidence ?? null;
  const issue = task.error ?? task.blockReason ?? task.blockingReason ?? null;
  const readiness = dependencyReadiness(workflow, task);
  return <aside className="inspector" aria-label="节点详情">
    <div className="inspector-head"><div><div className="eyebrow">节点详情</div><div className="inspector-sub">只读展示 Controller 快照</div></div><button type="button" className="icon-button close-inspector" onClick={onClose} title="关闭详情" aria-label="关闭节点详情"><Icon name="close"/></button></div>
    <div className="inspector-scroll">
      <div className="detail-title"><div className={`detail-symbol tone-${status.tone}`}><Icon name="flow" size={17}/></div><div><h3>{task.title || '未命名节点'}</h3><span className={`status-pill tone-${status.tone}`}><i/>{status.label}</span></div></div>
      <p className="detail-description">{task.detail || '计划未记录任务说明。'}</p>
      <section className="detail-section"><h4>任务角色与阶段</h4><div className="meta-grid"><div><span>规划角色</span><strong>{task.role || '未记录'}</strong></div><div><span>执行阶段</span><strong>{task.stage || '未记录'}</strong></div></div></section>
      <section className="detail-section"><h4>执行身份</h4><div className="identity-card"><div><span>Agent 标识</span><CopyValue label="Agent 标识" value={task.agentId} onCopy={onCopy}/></div><div><span>派发记录 ID</span><CopyValue label="派发记录 ID" value={task.dispatchId} onCopy={onCopy}/></div></div><p className="detail-note">已有标识仅代表状态中存在记录，不表示 Agent 当前仍在运行。</p></section>
      <section className="detail-section"><h4>执行信息</h4><div className="meta-grid"><div><span>尝试次数</span><strong>{task.attempts == null ? '未知' : Number(task.attempts) > 0 ? `第 ${Number(task.attempts)} 次` : '尚未尝试'}</strong></div><div><span>更新时间</span><strong>{localizedDateTime(task.time)}</strong></div></div></section>
      <section className="detail-section"><h4>依赖关系 <small>{incoming.length} 项前置 · {outgoing.length} 项后续</small></h4><div className="dependency-list">
        {readiness.dependencies.length ? readiness.dependencies.map(item => <button type="button" key={`in-${item.id}`} className={`dependency-chip dep-${item.state}`} onClick={() => onJump(item.id)}><span>{({ satisfied: '已满足', waiting: '等待中', uncertain: '待对账', failed: '未通过' })[item.state]}</span>{item.title}<Icon name="chevron" size={13}/></button>) : <span className="muted">无前置依赖</span>}
        {!!readiness.missing.length && <p className="dependency-explanation">尚未满足：{readiness.missing.map(item => `${item.title}（${item.status}）`).join('、')}。此处只解释已记录的依赖，不派发 Agent。</p>}
        {outgoing.map(node => <button type="button" key={`out-${node.id}`} className="dependency-chip next" onClick={() => onJump(node.id)}><span>后续</span>{node.title}<Icon name="chevron" size={13}/></button>)}
        {!outgoing.length && <span className="muted">无后续依赖</span>}
      </div></section>
      <section className="detail-section"><h4>任务输入</h4><ValueBlock value={task.input}/></section>
      <section className="detail-section"><h4>执行输出</h4><ValueBlock value={task.output}/></section>
      <section className="detail-section"><h4>验收条件</h4><ValueBlock value={task.acceptanceCriteria}/></section>
      <section className="detail-section"><h4>验收结果</h4><ValueBlock value={task.acceptance}/></section>
      <section className="detail-section"><h4>验收证据</h4><ValueBlock value={evidence}/></section>
      {issue != null && <section className="detail-section issue-section"><h4>错误 / 阻塞原因</h4><ValueBlock value={issue}/></section>}
      <section className="detail-section"><h4>节点执行记录 <small>{events.length} 条</small></h4>
        {events.length ? <div className="event-list">{events.map((event, index) => {
          const label = localizedEventLabel(event);
          const raw = typeof event === 'string' ? null : event;
          return <details className="event-item" key={`${task.id}-${index}`}><summary><span className="event-dot"/><span>{String(label)}</span>{raw && <span className="event-expand">查看</span>}</summary>{raw && <pre>{JSON.stringify(raw, null, 2)}</pre>}</details>;
        })}</div> : <div className="value-block empty-value">当前快照没有此节点的执行记录。</div>}
      </section>
      <details className="technical-details"><summary>技术字段</summary><dl><dt>节点 ID</dt><dd><CopyValue label="节点 ID" value={task.id} onCopy={onCopy}/></dd><dt>原始状态值</dt><dd>{task.rawStatus || task.status || '未知'}</dd></dl></details>
    </div>
  </aside>;
}

function MetricButton({ label, value, active, onClick, tone = 'neutral' }) {
  return <button type="button" className={`metric-button tone-${tone} ${active ? 'is-active' : ''}`} onClick={onClick} aria-pressed={active}><strong>{value}</strong><span>{label}</span></button>;
}

function ConnectionDialog({ close, workflow, connected, lastReadAt, refresh }) {
  if (!close) return null;
  return <div className="dialog-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}><section className="dialog-card" role="dialog" aria-modal="true" aria-labelledby="connection-title">
    <button type="button" className="icon-button dialog-close" onClick={close} aria-label="关闭"><Icon name="close"/></button>
    <div className="dialog-icon"><Icon name="shield" size={21}/></div><div className="eyebrow">数据连接</div><h3 id="connection-title">Controller 连接状态</h3>
    <dl className="connection-list"><dt>连接</dt><dd><span className={`connection-state ${connected ? 'online' : 'offline'}`}>{connected ? '已连接' : '已断开'}</span></dd><dt>绑定 run</dt><dd><code>{expectedRunId}</code></dd><dt>状态版本</dt><dd>{workflow?.revision ?? '未知'}</dd><dt>快照状态</dt><dd>{localizedSnapshotStatus(workflow?.snapshotStatus)}</dd><dt>最近读取</dt><dd>{lastReadAt ? lastReadAt.toLocaleString() : '尚未成功读取'}</dd><dt>来源</dt><dd>V5 Controller 只读视图接口</dd></dl>
    <div className="dialog-actions"><button type="button" className="button-secondary" onClick={close}>关闭</button><button type="button" className="button-primary" onClick={refresh}>重新读取</button></div>
  </section></div>;
}

function HelpDialog({ close }) {
  return <div className="dialog-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}><section className="dialog-card" role="dialog" aria-modal="true" aria-labelledby="help-title">
    <button type="button" className="icon-button dialog-close" onClick={close} aria-label="关闭"><Icon name="close"/></button><div className="dialog-icon"><Icon name="help" size={21}/></div><div className="eyebrow">使用说明</div><h3 id="help-title">查看真实隔离 run</h3>
    <p className="dialog-copy">此面板只读展示当前 run 的 Controller 快照。状态会自动刷新；连接失败或 run 不匹配时会清除旧内容。节点状态不在此处编辑，已记录的 Agent 标识也不代表 Agent 仍在运行。</p>
    <div className="help-steps"><div><b>01</b><span>切换时间线或 DAG 查看同一批节点。</span></div><div><b>02</b><span>点击节点查看输入、输出、依赖与执行记录。</span></div><div><b>03</b><span>详情中的依赖按钮可跳转到相邻节点。</span></div></div>
    <div className="dialog-actions"><button type="button" className="button-primary" onClick={close}>知道了</button></div>
  </section></div>;
}

function App() {
  const { view, error, connected, refreshing, lastReadAt, refresh } = useWorkflow();
  const [theme, setTheme] = useState(() => localStorage.getItem('v51-theme') === 'light' ? 'light' : 'dark');
  const [mode, setMode] = useState('timeline');
  const [selectedId, setSelectedId] = useState(null);
  const [filter, setFilter] = useState('all');
  const [dialog, setDialog] = useState('');
  const [notice, setNotice] = useState('');
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [initialDagFitDone, setInitialDagFitDone] = useState(false);
  const noticeTimer = useRef(null);
  const workflow = view;
  const nodes = workflow?.nodes || [];
  const edges = workflow?.edges || [];
  const selected = nodes.find(node => node.id === selectedId) || null;

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('v51-theme', theme);
  }, [theme]);

  const counts = useMemo(() => summarizeNodes(nodes), [nodes]);
  const visibleNodes = useMemo(() => filterNodes(nodes, filter), [nodes, filter]);

  useEffect(() => {
    if (selectedId && !visibleNodes.some(node => node.id === selectedId)) setSelectedId(visibleNodes[0]?.id || null);
  }, [selectedId, visibleNodes]);

  const flash = useCallback(message => {
    setNotice(message);
    if (noticeTimer.current) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(''), 2600);
  }, []);

  const copyValue = useCallback(async (value, label) => {
    try {
      await navigator.clipboard.writeText(value);
      flash(`${label}已复制`);
    } catch {
      flash(`${label}：${value}`);
    }
  }, [flash]);

  const selectNode = useCallback(id => {
    setFilter('all');
    setSelectedId(id);
    setDetailsOpen(true);
    if (mode === 'timeline') window.requestAnimationFrame(() => document.querySelector(`[data-node-id="${CSS.escape(id)}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' }));
  }, [mode]);

  const statusFilter = key => { setFilter(key); setSelectedId(null); if (key !== 'all') setDetailsOpen(false); };

  if (!workflow) return <main className="connection-screen" data-theme={theme}>
    <div className="connection-card"><div className="brand-mark"><Icon name="flow" size={20}/></div><div className="eyebrow">V5.4.3 · ZCode 时间线适配版</div><h1>{error ? '工作流连接中断' : expectedRunId ? '正在读取工作流' : '无法确定工作流'}</h1>
      <p>{error || '正在读取 Controller 快照。'}</p><div className="connection-bound"><span>绑定的 run ID</span><code>{expectedRunId || '链接未提供 run_id'}</code></div>
      <div className="connection-notice"><span className="connection-pulse offline"/>{connected ? '正在同步' : '没有可信状态快照'}</div><button className="button-primary" type="button" onClick={refresh} disabled={refreshing}><Icon name="refresh" size={15}/>{refreshing ? '正在重新读取' : '重新连接'}</button>
    </div>
  </main>;

  const done = counts.completed + counts.accepted;
  const approvalLabel = ({ pending: '等待确认', decided_approved: '已批准，待主 Agent 消费', consumed: '已批准并消费', rejected: '已拒绝', modified: '已返回修改', closed: '已关闭', expired: '已过期' })[workflow.approval?.status] || '暂无记录';
  const summaryText = localizedSummary(workflow);
  const sourceState = snapshotFreshness(workflow);
  const lastReadLabel = lastReadAt ? lastReadAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '尚无成功读取';

  return <div className={`app-shell ${detailsOpen ? 'with-inspector' : ''}`} data-theme={theme}>
    <header className="topbar">
      <div className="brand"><div className="brand-mark"><Icon name="flow" size={19}/></div><div><strong>动态工作流</strong><span>隔离只读工作台</span></div></div>
      <div className="run-context"><span className={`connection-pulse ${connected ? 'online' : 'offline'}`}/><span>{connected ? 'Controller 已连接' : '连接已断开'}</span><span className="top-separator"/><span className="run-short">运行 {workflow.runId.slice(0, 8)}</span><button type="button" className="small-copy" onClick={() => copyValue(workflow.runId, 'run ID')} title="复制完整 run ID" aria-label="复制完整 run ID"><Icon name="copy" size={13}/></button></div>
      <div className="top-actions"><span className="read-time">最近同步 {lastReadLabel}</span><button type="button" className={`icon-button refresh-button ${refreshing ? 'is-loading' : ''}`} onClick={refresh} title="立即读取最新状态" aria-label="刷新状态" disabled={refreshing}><Icon name="refresh" size={17}/></button><button type="button" className="icon-button theme-button" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} title={theme === 'dark' ? '切换浅色主题' : '切换深色主题'} aria-label={theme === 'dark' ? '切换浅色主题' : '切换深色主题'}><Icon name={theme === 'dark' ? 'sun' : 'moon'} size={17}/><span>{theme === 'dark' ? '浅色' : '深色'}</span></button></div>
    </header>

    <div className="app-body">
      <nav className="side-rail" aria-label="工作台导航"><button type="button" className="rail-button active" title="工作流" aria-label="工作流视图" onClick={() => setMode('timeline')}><Icon name="flow" size={18}/></button><button type="button" className={`rail-button ${mode === 'dag' ? 'active-soft' : ''}`} title="依赖图" aria-label="切换到依赖图" onClick={() => setMode('dag')}><Icon name="dag" size={18}/></button><div className="rail-spacer"/><button type="button" className="rail-button" title="数据连接状态" aria-label="查看数据连接状态" onClick={() => setDialog('connection')}><Icon name="shield" size={17}/></button><button type="button" className="rail-button" title="使用说明" aria-label="打开使用说明" onClick={() => setDialog('help')}><Icon name="help" size={17}/></button><div className="rail-version">5.4.3</div></nav>

      <main className="workspace">
        <section className="workspace-heading"><div className="title-stack"><div className="breadcrumbs">工作流 <Icon name="chevron" size={12}/><span>隔离运行</span></div><div className="title-line"><div><h1>{workflow.title || '未命名工作流'}</h1><p>{workflow.subtitle || '当前快照没有提供任务说明。'}</p></div><span className="readonly-badge"><i/>真实隔离状态</span></div></div>
          <div className="heading-actions"><div className="view-switch" role="tablist" aria-label="工作流视图"><button type="button" role="tab" aria-selected={mode === 'timeline'} className={mode === 'timeline' ? 'active' : ''} onClick={() => setMode('timeline')}><Icon name="timeline" size={15}/>时间线</button><button type="button" role="tab" aria-selected={mode === 'dag'} className={mode === 'dag' ? 'active' : ''} onClick={() => setMode('dag')}><Icon name="dag" size={15}/>工作流图</button></div>
            {detailsOpen && <button type="button" className="button-secondary show-details" onClick={() => setDetailsOpen(false)}><Icon name="panel" size={15}/>隐藏详情</button>}
            {!detailsOpen && selected && <button type="button" className="button-secondary show-details" onClick={() => setDetailsOpen(true)}><Icon name="panel" size={15}/>打开详情</button>}
          </div>
        </section>

         <section className="status-banner"><div className="status-banner-left"><span className="status-icon"><Icon name="shield" size={16}/></span><div><strong>只读监视</strong><span>节点状态来自 Controller 快照；本页面不会修改任务或审批状态。</span></div></div><div className="status-banner-right"><button type="button" onClick={() => setDialog('connection')}>状态来源 <Icon name="chevron" size={13}/></button><span className={`freshness ${sourceState.key === 'fresh' ? 'fresh' : 'stale'}`}><i/>{sourceState.label}</span></div></section>

        <div className="main-grid">
          <section className="canvas-column">
            <section className="filter-row" aria-label="节点状态筛选"><div className="filter-title"><span>任务</span><span className="filter-count">{visibleNodes.length} / {nodes.length}</span></div><div className="filter-controls">
              <MetricButton label="全部" value={counts.all} active={filter === 'all'} onClick={() => statusFilter('all')}/>
              <MetricButton label="执行中" value={counts.running + counts.claimed} tone="active" active={filter === 'running' || filter === 'claimed'} onClick={() => statusFilter('running')}/>
              <MetricButton label="等待中" value={counts.waiting} tone="waiting" active={filter === 'waiting'} onClick={() => statusFilter('waiting')}/>
              <MetricButton label="已完成" value={done} tone="success" active={filter === 'finished'} onClick={() => statusFilter('finished')}/>
              <MetricButton label="需关注" value={counts.attention + counts.needs_input} tone="warning" active={filter === 'attention'} onClick={() => statusFilter('attention')}/>
            </div><span className="plan-version">状态版本 <b>{workflow.revision ?? '未知'}</b><span/>计划版本 <b>{workflow.planVersion ?? '未知'}</b></span></section>

            <section className="canvas-frame"><div className="canvas-toolbar"><div><div className="eyebrow">{mode === 'timeline' ? '执行路径' : '任务依赖'}</div><strong>{mode === 'timeline' ? '阶段时间线' : 'DAG 依赖图'}</strong><span>{mode === 'timeline' ? '按计划顺序查看节点与依赖汇合' : '拖动画布查看 · 节点与连线只读'}</span></div><div className="canvas-toolbar-right"><span className="canvas-node-total">{visibleNodes.length} 个节点 <span>·</span> {edges.length} 条依赖</span>{selected && !detailsOpen && <button type="button" className="icon-button detail-toggle" onClick={() => setDetailsOpen(true)} title="打开所选节点详情" aria-label="打开所选节点详情"><Icon name="panel" size={16}/></button>}</div></div>
              {mode === 'timeline' ? <Timeline workflow={workflow} summaryText={summaryText} visibleNodes={visibleNodes} selectedId={selectedId} onSelect={selectNode}/> : <div className="dag-container"><ReactFlowProvider><GraphCanvas workflow={workflow} visibleNodes={visibleNodes} selectedId={selectedId} onSelect={selectNode} initialFitDone={initialDagFitDone} onInitialFit={() => setInitialDagFitDone(true)}/></ReactFlowProvider><div className="dag-helper"><span>滚轮缩放</span><span>拖动空白处平移</span><span>点击节点查看详情</span></div></div>}
            </section>

            <section className="overview-grid"><div className="overview-card run-card"><div className="card-title"><div><div className="eyebrow">运行概况</div><h3>本次执行</h3></div><span className="card-mark"><Icon name="list" size={18}/></span></div><p>{summaryText}</p><div className="run-facts"><div><span>节点</span><strong>{nodes.length}</strong></div><div><span>依赖</span><strong>{edges.length}</strong></div><div><span>已完成</span><strong>{counts.completed}</strong></div><div><span>已验收</span><strong>{counts.accepted}</strong></div></div><div className="snapshot-line"><span className={`snapshot-dot ${workflow.snapshotStatus === 'published' ? 'online' : 'offline'}`}/><span>快照 {localizedSnapshotStatus(workflow.snapshotStatus)}</span><span>·</span><span>状态版本 {workflow.revision ?? '未知'}</span></div></div>
              <div className="overview-card approval-card"><div className="card-title"><div><div className="eyebrow">计划记录</div><h3>计划确认</h3></div><span className={`approval-pill ${workflow.approval?.status === 'consumed' ? 'approved' : ''}`}>{approvalLabel}</span></div><p>该记录只展示 Controller 保存的决定，不提供重复提交入口。</p><div className="approval-identifiers"><div><span>请求 ID</span><CopyValue label="请求 ID" value={workflow.approval?.request_id} onCopy={copyValue}/></div><div><span>计划摘要</span><CopyValue label="计划摘要" value={workflow.approval?.plan_sha256} onCopy={copyValue}/></div></div></div>
            </section>
            <section className="source-foot"><span>只读数据源 · V5 Controller</span><span>最近成功读取 {lastReadLabel}</span><span>run {workflow.runId.slice(0, 8)}</span><button type="button" onClick={() => setDialog('connection')}>连接详情</button></section>
          </section>
          {detailsOpen && <Inspector task={selected} workflow={workflow} onClose={() => setDetailsOpen(false)} onJump={selectNode} onCopy={copyValue}/>}
        </div>
      </main>
    </div>
    {notice && <div className="toast" role="status"><Icon name="check" size={15}/>{notice}</div>}
    {dialog === 'connection' && <ConnectionDialog close={() => setDialog('')} workflow={workflow} connected={connected} lastReadAt={lastReadAt} refresh={refresh}/>}
    {dialog === 'help' && <HelpDialog close={() => setDialog('')}/>}
  </div>;
}

createRoot(document.getElementById('root')).render(<React.StrictMode><App/></React.StrictMode>);
