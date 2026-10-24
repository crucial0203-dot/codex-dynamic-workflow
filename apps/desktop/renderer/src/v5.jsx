import React, { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Background, BackgroundVariant, Controls, Handle, Position, ReactFlow, ReactFlowProvider, useReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import './styles.css';
import './overrides.css';
import './v5.css';

const STATUS = {
  completed: ['已完成', 'done'], running: ['记录为进行中', 'running'], waiting: ['等待中', 'waiting'],
  failed: ['失败', 'failed'], blocked: ['阻塞 / 待对账', 'blocked'], review: ['待验收', 'review']
};

const browserBridge = {
  getSnapshot: async () => { const r=await fetch('/view',{credentials:'same-origin',cache:'no-store'}); return r.json(); },
  command: async body => { const r=await fetch('/command',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}); const j=await r.json(); if(!r.ok)throw new Error(j.error||`HTTP ${r.status}`); return j; },
  interaction: async body => { const r=await fetch('/interaction',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}); const j=await r.json(); if(!r.ok)throw new Error(j.error||`HTTP ${r.status}`); return j; },
  planDecision: async body => { const r=await fetch('/plan-approval',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}); const j=await r.json(); if(!r.ok)throw new Error(j.error||`HTTP ${r.status}`); return j; },
  onSnapshot: callback => { const timer=setInterval(callback,1200); return ()=>clearInterval(timer); }
};
const bridge = () => window.workflowV5 || browserBridge;

function useWorkflow() {
  const [view, setView] = useState(null);
  const [error, setError] = useState('');
  const [connected, setConnected] = useState(false);
  const refresh = useCallback(async () => {
    try {
      const next = await bridge().getSnapshot();
      if (!next?.ok) { setView(null); setError(next?.error?.message || '状态快照不可用'); setConnected(false); return; }
      setView(next); setError(''); setConnected(true);
    } catch (e) { setView(null); setError('Controller 连接断开'); setConnected(false); }
  }, []);
  useEffect(() => {
    refresh();
    const off = bridge().onSnapshot(refresh);
    const timer = setInterval(refresh, 1800);
    return () => { clearInterval(timer); off?.(); };
  }, [refresh]);
  return { view, error, connected, refresh };
}

function NodeCard({ data, selected }) {
  const [label, state] = STATUS[data.status] || STATUS.blocked;
  return <div className={`flow-node ${state} ${selected ? 'selected' : ''}`}>
    <Handle type="target" position={Position.Left} />
    <div className="node-top"><span className="node-icon">◈</span><span className="node-role">{data.role}</span><span className={`state-dot ${state}`} /></div>
    <div className="node-title">{data.title}</div>
    <div className="node-bottom"><span className={`state-label ${state}`}>{label}</span><span className="node-time">#{data.attempts}</span></div>
    <Handle type="source" position={Position.Right} />
  </div>;
}

async function layoutGraph(workflow) {
  const { default: ELK } = await import('elkjs/lib/elk.bundled.js');
  const elk = new ELK();
  return elk.layout({ id: 'root', layoutOptions: { 'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.spacing.nodeNode': '40', 'elk.layered.spacing.nodeNodeBetweenLayers': '76', 'elk.nodeSize.constraints': '[MINIMUM_SIZE]' },
    children: workflow.nodes.map(n => ({ id: n.id, width: 236, height: 132 })),
    edges: workflow.edges.map(([a,b], i) => ({ id: `e${i}`, sources: [a], targets: [b] })) });
}

function Graph({ workflow, selected, onSelect }) {
  const [nodes, setNodes] = useState([]); const [edges, setEdges] = useState([]); const [host, setHost] = useState(null); const { fitView } = useReactFlow();
  useEffect(() => { let alive = true; layoutGraph(workflow).then(g => { if (!alive) return; const byId = Object.fromEntries(workflow.nodes.map(n => [n.id,n])); setNodes(g.children.map(n => ({ id:n.id, type:'workflow', position:{x:n.x,y:n.y}, data:byId[n.id], draggable:false, connectable:false }))); setEdges(workflow.edges.map(([source,target],i) => ({ id:`edge-${i}`,source,target,type:'smoothstep',animated:false,style:{stroke:'var(--edge)',strokeWidth:1.7},markerEnd:{type:'arrowclosed',color:'var(--edge)'} }))); setTimeout(()=>fitView({padding:.2,duration:220}),80); }); return ()=>{alive=false}; }, [workflow, fitView]);
  useEffect(() => { if(!host)return; const observer=new ResizeObserver(()=>fitView({padding:.2,duration:160})); observer.observe(host); return ()=>observer.disconnect(); }, [host,fitView]);
  return <div className="graph-wrap" ref={setHost}><ReactFlow nodes={nodes} edges={edges} nodeTypes={{workflow:NodeCard}} onNodeClick={(_,n)=>onSelect(n.id)} nodesDraggable={false} nodesConnectable={false} elementsSelectable fitView minZoom={.2} maxZoom={1.4}><Background variant={BackgroundVariant.Dots} gap={22} size={1} color="var(--grid)"/><Controls showInteractive={false}/></ReactFlow></div>;
}

function Timeline({ workflow, selectedId, onSelect }) {
  const done = workflow.nodes.filter(n => n.status === 'completed').length;
  const progress = workflow.nodes.length ? Math.round(done / workflow.nodes.length * 100) : 0;
  return <section className="timeline-shell">
    <div className="timeline-heading"><div><div className="eyebrow">EXECUTION OVERVIEW <span className="live-dot"/></div><h2>{workflow.title}</h2><p>revision {workflow.revision} · plan v{workflow.planVersion} · {workflow.summary}</p></div><div className="progress-summary"><strong>{progress}<small>%</small></strong><span>已验收节点</span><div className="progress-track"><i style={{width:`${progress}%`}}/></div></div></div>
    <div className="timeline-scroll"><div className="timeline-track" style={{'--stage-count':workflow.nodes.length}}><div className="rail"/>{workflow.nodes.map((n,i)=>{const [label,state]=STATUS[n.status]||STATUS.blocked;return <button className={`stage ${state} ${selectedId===n.id?'selected':''}`} key={n.id} style={{'--i':i}} onClick={()=>onSelect(n.id)}><span className={`stage-marker ${state}`}>{state==='done'?'✓':state==='running'?<i/>:String(i+1).padStart(2,'0')}</span><span className="stage-name">{n.title}</span><span className={`stage-status ${state}`}>{label}</span><span className="stage-agent">{n.role}</span></button>})}</div></div>
    <div className="timeline-footer"><span><b>{done}</b> 已完成 <i/> <b>{workflow.nodes.filter(n=>n.status==='running').length}</b> 状态进行中 <i/> <b>{workflow.nodes.length-done-workflow.nodes.filter(n=>n.status==='running').length}</b> 其他状态</span><span>点选节点查看 state.json 映射详情</span></div>
  </section>;
}

function Inspector({ task, workflow, onClose }) {
  if(!task) return <aside className="inspector empty-inspector"><div className="empty-orbit">⌁</div><strong>选择一个工作流阶段</strong><p>查看持久状态中的依赖、尝试和事件记录。</p></aside>;
  const [label,state]=STATUS[task.status]||STATUS.blocked;
  const incoming=workflow.edges.filter(([,to])=>to===task.id).map(([from])=>workflow.nodes.find(n=>n.id===from)?.title);
  const outgoing=workflow.edges.filter(([from])=>from===task.id).map(([,to])=>workflow.nodes.find(n=>n.id===to)?.title);
  return <aside className="inspector"><div className="inspector-head"><span className="eyebrow">NODE DETAILS · {task.rawStatus}</span><button className="icon-button close-inspector" onClick={onClose}>×</button></div>
    <div className="detail-title-row"><span className="detail-icon">◈</span><div><h3>{task.title}</h3><span className={`detail-status ${state}`}><i/>{label}</span></div></div>
    <p className="detail-description">{task.detail}</p>
    <div className="detail-agent"><div className="agent-avatar">{task.agentId?'A':'?'}</div><div><span>Agent ID（仅已记录值）</span><strong>{task.agentId||'未知'}</strong></div><span className="demo-tag">ISOLATED</span></div>
    <div className="detail-section"><div className="section-label">执行元数据</div><div className="io-card">attempts: {task.attempts} · dispatch: {task.dispatchId||'未知'}<br/>更新时间：{task.time||'未知'}</div></div>
    <div className="detail-section"><div className="section-label">依赖关系</div><div className="dependency-list">{incoming.length?incoming.map((x,i)=><span key={i} className="dependency-chip">↑ {x}</span>):<span className="muted">无前置依赖</span>}{outgoing.map((x,i)=><span key={`o${i}`} className="dependency-chip next">↓ {x}</span>)}</div></div>
    <div className="detail-section"><div className="section-label">产物 / 阻塞</div><div className="io-card">{task.output}{task.detail&&task.rawStatus!=='已完成'?<><br/>{task.detail}</>:null}</div></div>
    <div className="detail-section"><div className="section-label">执行记录 <span className="count">{task.events.length}</span></div><div className="event-list">{task.events.map((ev,i)=><div className="event" key={i}><i/><span>{ev}</span></div>)}</div></div>
    <div className="inspector-foot">隔离 run · state 来自 V4.1 schema 兼容副本</div>
  </aside>;
}

function App() {
  const {view,error,connected,refresh}=useWorkflow();
  const [theme,setTheme]=useState('dark'); const [mode,setMode]=useState('timeline'); const [selected,setSelected]=useState('inspect-ui'); const [notice,setNotice]=useState(''); const [modal,setModal]=useState(''); const [editText,setEditText]=useState('');
  useEffect(()=>{document.documentElement.dataset.theme=theme},[theme]);
  useEffect(()=>{if(view?.nodes&&!view.nodes.some(n=>n.id===selected))setSelected(view.nodes[0]?.id||'')},[view,selected]);
  const workflow=view;
  const selectedNode=workflow?.nodes.find(n=>n.id===selected);
  const flash=(s)=>{setNotice(s);setTimeout(()=>setNotice(''),3500)};
  const interact=async outcome=>{try{const a=workflow?.approval;if(!a?.request_id)throw new Error('当前没有有效计划确认请求');const request={request_id:a.request_id,run_id:a.run_id,plan_version:a.plan_version,plan_sha256:a.plan_sha256,outcome,comment:outcome==='modified'?editText:''};const r=await bridge().planDecision(request);await refresh();setModal('');flash(`计划确认已记录：${r.status} · ${r.request_id.slice(0,8)}`)}catch(e){flash(`确认未记录：${e.message}`)}};
  if(!workflow)return <div className="v5-loading"><div className="v5-loader"/><strong>{error||'连接隔离 Controller…'}</strong><span>安全状态：{connected?'connected':'disconnected'} · 未显示旧快照</span><button className="btn subtle" onClick={refresh}>重连</button></div>;
  return <div className="app-shell" data-theme={theme}><header className="topbar"><div className="brand"><div className="brand-mark">✳</div><div><strong>Dynamic Workflow</strong><span>V5 · Windows controller</span></div></div><div className="top-context"><span className="crumb">run</span><span className="slash">/</span><code>{workflow.runId.slice(0,8)}</code></div><div className="top-actions"><span className={`demo-pill ${connected?'v5-online':''}`}><i/>{connected?'隔离 state 已连接':'已断开'}</span><button className="icon-button theme-button" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?'☼':'☾'}<span>{theme==='dark'?'浅色':'深色'}</span></button></div></header>
    <div className="body-grid"><nav className="rail-nav"><div className="nav-active">⌘</div><div>◈</div><div className="nav-spacer"/><div title="连接与安全">?</div><div className="nav-user">V5</div></nav><main className="workspace"><div className="workspace-head"><div><div className="breadcrumbs">隔离验收 <span>/</span> Controller run</div><h1>{workflow.title}</h1><p>{workflow.subtitle}</p></div><div className="head-right"><div className="run-meta"><span className="run-led"/><span>revision {workflow.revision}</span><span className="meta-sep">·</span><span>plan v{workflow.planVersion}</span></div><div className="head-controls"><div className="view-switch"><button className={mode==='timeline'?'active':''} onClick={()=>setMode('timeline')}>时间线</button><button className={mode==='dag'?'active':''} onClick={()=>setMode('dag')}>展开工作流 ↗</button></div><span className="readonly-pill">只读监视 · Controller 提交</span></div></div></div>
      <div className="demo-alert"><span className="alert-icon">ⓘ</span><span><strong>隔离测试模式</strong>　面板只读展示 Controller 快照；节点完成状态必须来自实际执行结果与验收证据。</span><button onClick={()=>flash(`快照：${workflow.snapshotStatus} · ${workflow.freshness}`)}>状态来源</button></div>
      {mode==='timeline'?<Timeline workflow={workflow} selectedId={selected} onSelect={setSelected}/>:<section className="dag-shell"><div className="dag-toolbar"><div><div className="eyebrow">ADVANCED DAG</div><strong>任务依赖图 <span className="node-count">{workflow.nodes.length} 节点 · {workflow.edges.length} 依赖</span></strong></div><span className="readonly-pill">◉ 只读画布</span></div><ReactFlowProvider><Graph workflow={workflow} selected={selected} onSelect={setSelected}/></ReactFlowProvider><div className="dag-hint">滚轮缩放 · 拖动画布平移 · 节点依赖不可编辑 <span>ELK 自动布局</span></div></section>}
      <div className="lower-grid"><section className="summary-card"><div className="card-heading"><div><div className="eyebrow">WORKFLOW SUMMARY</div><h3>提交摘要</h3></div><span className="summary-mark">✦</span></div><p>{workflow.summary}</p><div className="summary-bottom"><div className="summary-stat"><strong>{workflow.nodes.length}</strong><span>节点</span></div><div className="summary-stat"><strong>{workflow.edges.length}</strong><span>依赖</span></div><div className="summary-stat"><strong>{workflow.nodes.filter(n=>n.status==='running').length}</strong><span>state 进行中</span></div><button className="text-button" onClick={()=>setMode(mode==='dag'?'timeline':'dag')}>{mode==='dag'?'收起 DAG':'查看完整 DAG'} →</button></div><div className="v5-freshness">快照 revision {workflow.revision} · {workflow.freshness==='confirmed_sync'?'与 Controller 提交 revision 一致':'快照可能落后'}</div></section>
       <section className="approval-card"><div className="approval-top"><div className="approval-icon">✧</div><div><div className="eyebrow">ISOLATED PLAN APPROVAL <span className="demo-mini">V5 RUN</span></div><h3>计划确认</h3></div><span className="approval-state">{workflow.approval.status}</span></div><p>绑定 request {workflow.approval.request_id?.slice(0,8)} · plan v{workflow.approval.plan_version} · SHA-256 {workflow.approval.plan_sha256?.slice(0,12)}…。批准后仍需主 Agent 复核并消费回执，Controller 才允许 claim。</p><div className="approval-actions">{workflow.approval.status==='pending'?<><button className="btn approve" onClick={()=>setModal('approve')}>✓　批准本计划</button><button className="btn subtle" onClick={()=>setModal('edit')}>✎　返回修改</button><button className="btn ghost-danger" onClick={()=>setModal('reject')}>拒绝</button><button className="btn subtle" onClick={()=>interact('closed')}>关闭请求</button></>:<span className="readonly-pill">{workflow.approval.status==='consumed'?'主 Agent 已消费确认':workflow.approval.status==='decided_approved'?'等待主 Agent 消费':workflow.approval.status}</span>}</div></section></div>
      <footer className="workspace-footer"><span>V5.0 isolated product <i/> authoritative state: state.json</span><span>窗口操作不代替 Codex 原生权限审批</span></footer></main><Inspector task={selectedNode} workflow={workflow} onClose={()=>setSelected('')}/></div>
     {notice&&<div className="toast"><span>✓</span>{notice}</div>}{modal&&<div className="modal-scrim"><div className="modal-card"><button className="icon-button modal-x" onClick={()=>setModal('')}>×</button><div className="modal-symbol">✧</div><h3>{modal==='approve'?'批准隔离 V5 计划':modal==='reject'?'拒绝隔离计划':'返回计划修改'}</h3><p>决定绑定 run、request ID、plan version 和计划 SHA-256。窗口关闭不会批准；批准后主 Agent 还须核验并显式消费回执。此确认不替代 Codex 原生权限审批。</p>{modal==='edit'&&<textarea value={editText} onChange={e=>setEditText(e.target.value)} placeholder="描述需要修改的计划内容…"/>}<div className="modal-actions"><button className="btn subtle" onClick={()=>setModal('')}>返回</button><button className="btn primary" onClick={()=>interact(modal==='approve'?'approved':modal==='reject'?'rejected':'modified')}>提交决定</button></div></div></div>}</div>;
}

createRoot(document.getElementById('root')).render(<React.StrictMode><App/></React.StrictMode>);
