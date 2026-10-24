import React, { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Background, BackgroundVariant, Controls, ReactFlow, ReactFlowProvider, Handle, Position, useReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import './styles.css';
import './overrides.css';

const STATUS = {
  completed: ['已完成', 'done'], running: ['运行中', 'running'], waiting: ['等待中', 'waiting'],
  failed: ['失败', 'failed'], blocked: ['阻塞', 'blocked'], review: ['待验收', 'review']
};

/**
 * @typedef {Object} WorkflowNodeViewModel
 * @property {string} id
 * @property {string} title
 * @property {string} role
 * @property {'completed'|'running'|'waiting'|'failed'|'blocked'|'review'} status
 * @property {string} detail
 * @property {string} input
 * @property {string} output
 * @property {string} time
 * @property {string} icon
 * @property {string[]} events
 */
/**
 * Read-only UI contract; it contains display facts only and has no workflow mutation methods.
 * @typedef {Object} WorkflowViewModel
 * @property {string} runId
 * @property {string} title
 * @property {string} subtitle
 * @property {string} summary
 * @property {string} mode
 * @property {string} updated
 * @property {WorkflowNodeViewModel[]} nodes
 * @property {[string,string][]} edges
 * @property {{label:string,state:'demo-only'}} approval
 */
// Demo-only adapter. A future V4.1 adapter can map a validated read-only snapshot into this contract.
const model = (id, title, subtitle, summary, nodes, edges) => ({
  runId: id, title, subtitle, summary, mode: '演示运行中', updated: '刚刚更新', nodes, edges,
  approval: { label: '等待用户确认', state: 'demo-only' }
});
const node = (id, title, role, status, detail, input, output, time, icon) => ({
  id, title, role, status, detail, input, output, time, icon,
  events: status === 'completed' ? ['任务已认领', 'Agent 执行完成', '质量检查通过'] : status === 'running' ? ['任务已认领', 'Agent 正在处理'] : ['等待依赖满足']
});
const DEMOS = {
  linear: model('demo-linear-01', '法学论文结构化阅读', '研究生读书笔记 · 线性流程', '从问题识别到可交付读书笔记，展示最简单的逐步依赖。', [
    node('goal','明确研究问题','规划 Agent','completed','拆出研究问题、阅读范围和笔记验收标准。','论文与课程要求','研究问题清单', '09:12','✳'),
    node('read','精读与摘录','研究 Agent','running','提取论文结构、核心论证与可引用证据。','论文正文','论证摘录与页码','09:16','⌕'),
    node('review','论证核验','核验 Agent','waiting','核对概念使用、论证链和结论边界。','论证摘录','核验清单','—','◇'),
    node('write','整理读书笔记','写作 Agent','waiting','按研究生读书笔记结构组织内容。','核验清单','读书笔记草稿','—','▤'),
    node('deliver','最终验收与交付','验收 Agent','waiting','检查结构、证据与引用后交付。','读书笔记草稿','验收记录与成稿','—','↗')
  ], [['goal','read'],['read','review'],['review','write'],['write','deliver']]),
  study: model('demo-study-02', '经济法专题研究与课堂演示', '学习工作流 · 并行研究与汇合', '资料研究和规范核验并行推进，在内容制作前汇合。', [
    node('plan','任务规划','规划 Agent','completed','确定专题边界、课堂目标与交付结构。','用户要求','研究计划','09:12','✳'),
    node('sources','资料研究','研究 Agent','completed','整理教材观点、案例和可靠史料来源。','研究计划','来源卡片','09:15','⌕'),
    node('law','法律核验','核验 Agent','running','核对现行法条、效力状态与适用条件。','研究计划','规范核验表','09:15','◇'),
    node('outline','内容架构','策划 Agent','waiting','将研究与规范核验汇总成教学叙事。','研究成果 + 法律核验','章节与页序','—','▤'),
    node('design','视觉制作','设计 Agent','waiting','形成页面视觉系统和示例图表。','章节与页序','演示文稿','—','◈'),
    node('qa','质量验收','验收 Agent','waiting','检查准确性、可读性、引用和版式。','演示文稿','验收记录','—','✓'),
    node('deliver','最终交付','主 Agent','waiting','整理文件并报告验证结果。','验收记录','交付文件','—','↗')
  ], [['plan','sources'],['plan','law'],['sources','outline'],['law','outline'],['outline','design'],['design','qa'],['qa','deliver']]),
  complex: model('demo-agent-03', '跨领域研究与交付工作流', 'Agent 工作流 · 复杂 DAG（12 节点）', '多条并行支线经过验证和汇总后进入交付。', [
    node('p','任务规划','Planner','completed','目标分解、范围界定和验收门禁。','任务描述','执行计划','10:02','✳'),
    node('s1','文献检索','Researcher A','completed','检索学术论文与专著。','执行计划','文献集 A','10:05','⌕'),
    node('s2','案例检索','Researcher B','completed','收集代表性案例和裁判材料。','执行计划','案例集 B','10:05','⌕'),
    node('s3','规范检索','Legal Analyst','running','整理有效规范与适用条件。','执行计划','规范集 C','10:06','◇'),
    node('s4','数据核验','Verifier','completed','核验来源元数据及引用定位。','执行计划','核验表 D','10:06','✓'),
    node('a1','文献综合','Synthesis Agent','waiting','比较研究结论与理论脉络。','文献集 A','文献综述','—','▤'),
    node('a2','案例归纳','Case Agent','waiting','抽取裁判规则和事实模式。','案例集 B','案例分析','—','▤'),
    node('a3','规范分析','Legal Agent','waiting','建立规范要件和涵摄框架。','规范集 C','法律分析','—','◇'),
    node('merge','证据汇合','Orchestrator','waiting','合并四条研究支线并标记冲突。','综述 + 案例 + 法律 + 核验','证据包','—','⇣'),
    node('draft','初稿撰写','Writer','waiting','依证据包生成结构化初稿。','证据包','初稿','—','▤'),
    node('qa1','事实与引用复核','Fact Checker','waiting','抽查关键事实、引文和来源。','初稿','复核意见','—','✓'),
    node('final','质量验收与交付','Editor','waiting','处理意见并打包最终成果。','复核意见','最终交付','—','↗')
  ], [['p','s1'],['p','s2'],['p','s3'],['p','s4'],['s1','a1'],['s2','a2'],['s3','a3'],['s4','merge'],['a1','merge'],['a2','merge'],['a3','merge'],['merge','draft'],['draft','qa1'],['qa1','final']])
};
const demoWorkflowAdapter = { read(dataset, overrides={}) { const base=DEMOS[dataset]; return {...base,key:dataset,nodes:base.nodes.map(n=>{const status=overrides[n.id]??n.status;if(status===n.status)return {...n};const events=status==='completed'?['任务已认领','Agent 执行完成','演示状态推进完成']:status==='running'?['等待依赖满足','演示状态推进','Agent 正在处理']:n.events;return {...n,status,events}})}; } };

async function computeLayout(workflow) {
  const { default: ELK } = await import('elkjs/lib/elk.bundled.js');
  const elk = new ELK();
  return elk.layout({
    id: 'root', layoutOptions: { 'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.spacing.nodeNode': '48', 'elk.layered.spacing.nodeNodeBetweenLayers': '84', 'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX' },
    children: workflow.nodes.map((n) => ({ id: n.id, width: 236, height: 132 })),
    edges: workflow.edges.map(([source,target], i) => ({ id: `e${i}`, sources: [source], targets: [target] }))
  });
}

const WorkflowNode = memo(function WorkflowNode({ data, selected }) {
  const [label, state] = STATUS[data.status] || STATUS.waiting;
  return <div className={`flow-node ${state} ${selected ? 'selected' : ''}`}>
    <Handle type="target" position={Position.Left} />
    <div className="node-top"><span className="node-icon">{data.icon}</span><span className="node-role">{data.role}</span><span className={`state-dot ${state}`} /></div>
    <div className="node-title">{data.title}</div>
    <div className="node-bottom"><span className={`state-label ${state}`}>{label}</span><span className="node-time">{data.time}</span></div>
    <Handle type="source" position={Position.Right} />
  </div>;
});

function Header({ theme, setTheme, view, setView, workflow, setDataset }) {
  return <header className="topbar">
    <div className="brand"><div className="brand-mark">✳</div><div><strong>Dynamic Workflow</strong><span>V4.2 · Design preview</span></div></div>
    <div className="top-context"><span className="crumb">工作流</span><span className="slash">/</span><select aria-label="选择演示数据" value={workflow.key} onChange={e=>setDataset(e.target.value)}><option value="linear">线性流程</option><option value="study">学习工作流</option><option value="complex">复杂 Agent 工作流</option></select></div>
    <div className="top-actions"><span className="demo-pill"><i/>演示数据 · 未连接 V4.1</span><button className="icon-button theme-button" onClick={()=>setTheme(theme==='dark'?'light':'dark')} title="切换主题">{theme==='dark'?'☼':'☾'}<span>{theme==='dark'?'浅色':'深色'}</span></button><div className="avatar">C</div></div>
  </header>;
}

function Timeline({ workflow, selectedId, onSelect }) {
  const count = workflow.nodes.length;
  const done = workflow.nodes.filter(n=>n.status==='completed').length;
  return <section className="timeline-shell">
    <div className="timeline-heading"><div><div className="eyebrow">EXECUTION OVERVIEW <span className="live-dot"/></div><h2>{workflow.title}</h2><p>{workflow.summary}</p></div><div className="progress-summary"><strong>{Math.round(done/count*100)}<small>%</small></strong><span>整体进度</span><div className="progress-track"><i style={{width:`${done/count*100}%`}}/></div></div></div>
    <div className="timeline-scroll"><div className="timeline-track" style={{'--stage-count':count}}><div className="rail"/><div className="rail-fill" style={{width:`${(Math.max(done-.5,0)/(count-1))*100}%`}}/>
      {workflow.nodes.map((n,i)=>{const [label,state]=STATUS[n.status]||STATUS.waiting;return <button className={`stage ${state} ${selectedId===n.id?'selected':''}`} key={n.id} style={{'--i':i}} onClick={()=>onSelect(n.id)}>
        <span className={`stage-marker ${state}`}>{state==='done'?'✓':state==='running'?<i/>:String(i+1).padStart(2,'0')}</span><span className="stage-name">{n.title}</span><span className={`stage-status ${state}`}>{label}</span><span className="stage-agent">{n.role}</span>
      </button>})}
    </div></div>
    <div className="timeline-footer"><span><b>{done}</b> 已完成 <i/> <b>{workflow.nodes.filter(n=>n.status==='running').length}</b> 运行中 <i/> <b>{count-done-workflow.nodes.filter(n=>n.status==='running').length}</b> 等待</span><span>选择阶段查看任务详情</span></div>
  </section>;
}

function GraphCanvas({ workflow, selectedId, onSelect }) {
  const [nodes,setNodes]=useState([]); const [edges,setEdges]=useState([]); const [container,setContainer]=useState(null); const {fitView}=useReactFlow();
  useEffect(()=>{let alive=true; computeLayout(workflow).then(layout=>{if(!alive)return;const dataById=Object.fromEntries(workflow.nodes.map(n=>[n.id,n]));setNodes(layout.children.map(n=>({id:n.id,type:'workflow',position:{x:n.x,y:n.y},data:dataById[n.id],draggable:false,connectable:false})));setEdges(workflow.edges.map(([source,target],i)=>({id:`edge-${i}`,source,target,type:'smoothstep',animated:dataById[target]?.status==='running',style:{stroke:dataById[target]?.status==='running'?'#8d7aff':'var(--edge)',strokeWidth:1.7},markerEnd:{type:'arrowclosed',color:'var(--edge)'}})));setTimeout(()=>fitView({padding:.2,duration:280}),240);});return()=>{alive=false}},[workflow,fitView]);
  useEffect(()=>{if(!container)return;let timer;const observer=new ResizeObserver(()=>{clearTimeout(timer);timer=setTimeout(()=>fitView({padding:.2,duration:180}),160)});observer.observe(container);return()=>{clearTimeout(timer);observer.disconnect()}},[container,fitView]);
  return <div className="graph-wrap" ref={setContainer}><ReactFlow nodes={nodes} edges={edges} nodeTypes={{workflow:WorkflowNode}} onNodeClick={(_,n)=>onSelect(n.id)} nodesDraggable={false} nodesConnectable={false} elementsSelectable fitView fitViewOptions={{padding:.2}} minZoom={.22} maxZoom={1.35} proOptions={{hideAttribution:false}}>
    <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="var(--grid)"/><Controls showInteractive={false}/>
  </ReactFlow></div>;
}

function Inspector({ task, workflow, onClose }) {
  if(!task)return <aside className="inspector empty-inspector"><div className="empty-orbit">⌁</div><strong>选择一个工作流阶段</strong><p>查看 Agent 职责、输入输出和执行事件。</p></aside>;
  const [label,state]=STATUS[task.status]||STATUS.waiting;
  const incoming=workflow.edges.filter(([,to])=>to===task.id).map(([from])=>workflow.nodes.find(n=>n.id===from)?.title);
  const outgoing=workflow.edges.filter(([from])=>from===task.id).map(([,to])=>workflow.nodes.find(n=>n.id===to)?.title);
  return <aside className="inspector"><div className="inspector-head"><span className="eyebrow">NODE DETAILS</span><button className="icon-button close-inspector" onClick={onClose} aria-label="关闭详情">×</button></div>
    <div className="detail-title-row"><span className="detail-icon">{task.icon}</span><div><h3>{task.title}</h3><span className={`detail-status ${state}`}><i/>{label}</span></div></div>
    <p className="detail-description">{task.detail}</p>
    <div className="detail-agent"><div className="agent-avatar">{task.role.slice(0,1)}</div><div><span>执行角色</span><strong>{task.role}</strong></div><span className="demo-tag">DEMO</span></div>
    <div className="detail-section"><div className="section-label">依赖关系</div><div className="dependency-list">{incoming.length?incoming.map((name,i)=><span key={i} className="dependency-chip">↑ {name}</span>):<span className="muted">无前置依赖</span>}{outgoing.map((name,i)=><span key={`o${i}`} className="dependency-chip next">↓ {name}</span>)}</div></div>
    <div className="detail-section"><div className="section-label">输入</div><div className="io-card"><span className="io-glyph">↙</span>{task.input}</div></div>
    <div className="detail-section"><div className="section-label">输出</div><div className="io-card"><span className="io-glyph">↗</span>{task.output}</div></div>
    <div className="detail-section"><div className="section-label">执行记录 <span className="count">{task.events.length}</span></div><div className="event-list">{task.events.map((ev,i)=><div className="event" key={i}><i className={i===task.events.length-1&&task.status==='running'?'event-active':''}/><span>{ev}</span><time>{i===task.events.length-1?task.time:'09:14'}</time></div>)}</div></div>
    <div className="inspector-foot">演示详情 · 非真实 Agent 状态</div>
  </aside>;
}

function ApprovalModal({ kind, close, message }) {
  if(!kind)return null;
  const title=kind==='approve'?'确认演示工作流？':kind==='reject'?'拒绝本次演示？':'提出修改意见';
  return <div className="modal-scrim" onMouseDown={e=>{if(e.target===e.currentTarget)close()}}><div className="modal-card"><button className="icon-button modal-x" onClick={close}>×</button><div className={`modal-symbol ${kind}`}>{kind==='approve'?'✓':kind==='reject'?'×':'✎'}</div><h3>{title}</h3><p>{kind==='approve'?'此操作只会改变原型中的演示状态，不会创建真实 run 或启动 Agent。':kind==='reject'?'演示状态将更新为“已拒绝”，不会影响任何真实任务。':'输入内容只保存在当前页面内，不会写入工作流文件。'}</p>{kind==='edit'&&<textarea value={message.value} onChange={e=>message.setValue(e.target.value)} placeholder="描述你希望调整的阶段、职责或依赖…"/>}<div className="modal-actions"><button className="btn subtle" onClick={close}>返回</button><button className={`btn ${kind==='reject'?'danger':kind==='approve'?'primary':'primary'}`} onClick={()=>message.onConfirm(kind)}>{kind==='approve'?'确认演示批准':kind==='reject'?'确认拒绝':'提交修改意见'}</button></div></div></div>;
}

function App() {
  const [theme,setTheme]=useState('dark'); const [dataset,setDataset]=useState('study'); const [view,setView]=useState('timeline'); const [selectedId,setSelectedId]=useState('law'); const [modal,setModal]=useState(null); const [notice,setNotice]=useState(''); const [editText,setEditText]=useState(''); const [statusOverrides,setStatusOverrides]=useState({});
  const workflow=useMemo(()=>demoWorkflowAdapter.read(dataset,statusOverrides[dataset]),[dataset,statusOverrides]);
  useEffect(()=>{document.documentElement.dataset.theme=theme},[theme]);
  useEffect(()=>{if(!workflow.nodes.some(n=>n.id===selectedId))setSelectedId(workflow.nodes.find(n=>n.status==='running')?.id||workflow.nodes[0].id)},[workflow,selectedId]);
  const selected=workflow.nodes.find(n=>n.id===selectedId);
  const advanceDemo=()=>{const states=Object.fromEntries(workflow.nodes.map(n=>[n.id,n.status]));const running=workflow.nodes.find(n=>states[n.id]==='running');if(running)states[running.id]='completed';const incoming=Object.fromEntries(workflow.nodes.map(n=>[n.id,[]]));workflow.edges.forEach(([from,to])=>incoming[to].push(from));const ready=workflow.nodes.filter(n=>states[n.id]==='waiting'&&incoming[n.id].every(id=>states[id]==='completed'));const start=running?ready:ready.slice(0,1);start.forEach(n=>states[n.id]='running');setStatusOverrides(prev=>({...prev,[dataset]:states}));const text=running?`${running.title} 已完成${start.length?` · ${start.map(n=>n.title).join('、')}开始运行`:''}`:(start.length?`${start.map(n=>n.title).join('、')}开始运行`:'演示流程已到终态');setNotice(`演示状态推进：${text}`);setTimeout(()=>setNotice(''),4200)};
  const action=kind=>{setModal(null);const texts={approve:'演示已批准 · 未启动真实工作流',reject:'演示已拒绝 · 未创建真实 run',edit:`演示修改意见已记录：${editText||'（空）'}`};setNotice(texts[kind]);setTimeout(()=>setNotice(''),4200)};
  return <div className="app-shell" data-theme={theme}>
    <Header theme={theme} setTheme={setTheme} view={view} setView={setView} workflow={workflow} setDataset={setDataset}/>
    <div className="body-grid"><nav className="rail-nav"><div className="nav-active">⌘</div><div title="演示工作流">◌</div><div title="节点与 Agent">◈</div><div className="nav-spacer"/><div title="帮助">?</div><div className="nav-user">C</div></nav>
      <main className="workspace"><div className="workspace-head"><div><div className="breadcrumbs">我的工作流 <span>/</span> V4.2 交互原型</div><h1>{workflow.title}</h1><p>{workflow.subtitle}</p></div><div className="head-right"><div className="run-meta"><span className="run-led"/><span>{workflow.mode}</span><span className="meta-sep">·</span><span>{workflow.runId}</span></div><div className="head-controls"><div className="view-switch"><button className={view==='timeline'?'active':''} onClick={()=>setView('timeline')}>时间线</button><button className={view==='dag'?'active':''} onClick={()=>setView('dag')}>展开工作流 <span className="expand-mark">↗</span></button></div><button className="demo-advance" onClick={advanceDemo}>▷　推进演示</button></div></div></div>
        <div className="demo-alert"><span className="alert-icon">ⓘ</span><span><strong>演示模式</strong>　以下为本地模拟数据，未连接 V4.1、真实 state.json、审批或 Agent。</span><button onClick={()=>setDataset('study')}>了解边界</button></div>
        {view==='timeline'?<Timeline workflow={workflow} selectedId={selectedId} onSelect={setSelectedId}/>:<section className="dag-shell"><div className="dag-toolbar"><div><div className="eyebrow">ADVANCED WORKFLOW</div><strong>任务依赖图 <span className="node-count">{workflow.nodes.length} 个节点 · {workflow.edges.length} 条依赖</span></strong></div><span className="readonly-pill">◉ 只读画布</span></div><ReactFlowProvider><GraphCanvas workflow={workflow} selectedId={selectedId} onSelect={setSelectedId}/></ReactFlowProvider><div className="dag-hint">滚轮缩放 · 拖动画布平移 · 点击节点查看详情 <span>布局由 ELK 自动计算</span></div></section>}
        <div className="lower-grid"><section className="summary-card"><div className="card-heading"><div><div className="eyebrow">WORKFLOW SUMMARY</div><h3>执行摘要</h3></div><span className="summary-mark">✦</span></div><p>{workflow.summary}</p><div className="summary-bottom"><div className="summary-stat"><strong>{workflow.nodes.length}</strong><span>工作节点</span></div><div className="summary-stat"><strong>{workflow.edges.length}</strong><span>依赖关系</span></div><div className="summary-stat"><strong>{workflow.nodes.filter(n=>n.status==='running').length}</strong><span>运行中 Agent</span></div><button className="text-button" onClick={()=>setView(view==='dag'?'timeline':'dag')}>{view==='dag'?'收起工作流':'查看完整 DAG'} <span>→</span></button></div></section>
          <section className="approval-card"><div className="approval-top"><div className="approval-icon">✧</div><div><div className="eyebrow">HUMAN CHECKPOINT <span className="demo-mini">DEMO</span></div><h3>工作流确认</h3></div><span className="approval-state">等待确认</span></div><p>请检查任务阶段和执行职责。下方操作仅更新原型中的演示反馈。</p><div className="approval-actions"><button className="btn approve" onClick={()=>setModal('approve')}>✓　批准演示</button><button className="btn subtle" onClick={()=>setModal('edit')}>✎　要求修改</button><button className="btn ghost-danger" onClick={()=>setModal('reject')}>拒绝</button></div></section></div>
        <footer className="workspace-footer"><span>V4.2 UI prototype <i/> 只读演示</span><span>前端展示模型 · 未来可映射 V4.1 · 当前无真实数据连接</span></footer>
      </main><Inspector task={selected} workflow={workflow} onClose={()=>setSelectedId(null)}/>
    </div>
    {notice&&<div className="toast"><span>✓</span>{notice}</div>}
    <ApprovalModal kind={modal} close={()=>setModal(null)} message={{value:editText,setValue:setEditText,onConfirm:action}}/>
  </div>;
}

createRoot(document.getElementById('root')).render(<React.StrictMode><App/></React.StrictMode>);
