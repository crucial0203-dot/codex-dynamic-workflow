export const statusDefinitions = {
  completed: { label: '已完成', category: 'completed', tone: 'success' },
  '已完成': { label: '已完成', category: 'completed', tone: 'success' },
  accepted: { label: '已验收', category: 'accepted', tone: 'success' },
  '已验收': { label: '已验收', category: 'accepted', tone: 'success' },
  running: { label: '记录为进行中', category: 'running', tone: 'active' },
  '进行中': { label: '进行中', category: 'running', tone: 'active' },
  rework: { label: '返工待执行', category: 'waiting', tone: 'warning' },
  '返工中': { label: '返工待执行', category: 'waiting', tone: 'warning' },
  ready: { label: '就绪', category: 'waiting', tone: 'waiting' },
  '就绪': { label: '就绪', category: 'waiting', tone: 'waiting' },
  waiting_dependencies: { label: '等待依赖', category: 'waiting', tone: 'waiting' },
  '等待依赖': { label: '等待依赖', category: 'waiting', tone: 'waiting' },
  '待执行': { label: '待执行', category: 'waiting', tone: 'waiting' },
  waiting: { label: '等待中', category: 'waiting', tone: 'waiting' },
  pending: { label: '等待中', category: 'waiting', tone: 'waiting' },
  '等待中': { label: '等待中', category: 'waiting', tone: 'waiting' },
  claimed: { label: '已认领', category: 'claimed', tone: 'active' },
  '已认领': { label: '已认领', category: 'claimed', tone: 'active' },
  failed: { label: '失败', category: 'failed', tone: 'danger' },
  '失败': { label: '失败', category: 'failed', tone: 'danger' },
  blocked: { label: '已阻塞', category: 'blocked', tone: 'danger' },
  '阻塞 / 待对账': { label: '阻塞 / 待对账', category: 'blocked', tone: 'danger' },
  unknown: { label: '未知', category: 'unknown', tone: 'muted' },
  '未知': { label: '未知', category: 'unknown', tone: 'muted' },
  reconciling: { label: '状态核对中', category: 'reconciling', tone: 'warning' },
  '状态核对中': { label: '状态核对中', category: 'reconciling', tone: 'warning' },
  cancelled: { label: '已取消', category: 'cancelled', tone: 'muted' },
  '已取消': { label: '已取消', category: 'cancelled', tone: 'muted' },
  needs_user_input: { label: '等待用户输入', category: 'needs_input', tone: 'warning' },
  '需用户输入': { label: '等待用户输入', category: 'needs_input', tone: 'warning' },
  review: { label: '待验收', category: 'review', tone: 'warning' },
  '待验收': { label: '待验收', category: 'review', tone: 'warning' }
};

export function statusOf(node) {
  if (node?.uiStatus && typeof node.uiStatus === 'object' && node.uiStatus.category) return node.uiStatus;
  const raw = node?.rawStatus;
  const key = raw && statusDefinitions[raw] ? raw : node?.status;
  return statusDefinitions[key] || { label: '未知状态', category: 'unknown', tone: 'muted', raw: raw || node?.status || 'unknown' };
}

export function projectGateStatus(workflow) {
  if (!workflow || !Array.isArray(workflow.nodes)) return workflow;
  const checkpoint = workflow.checkpoint;
  let gate = checkpoint?.operator_summary;
  if (typeof gate === 'string') {
    try { gate = JSON.parse(gate); } catch { gate = null; }
  }
  const validPassingGate = gate?.schema === 'v42_gate_status.v1'
    && gate?.run_id === workflow.runId
    && gate?.phase === 'prebuild'
    && gate?.passed === true
    && ['PASSED', 'PASSED_WITH_EXCEPTION'].includes(gate?.gate_status);
  const blocked = gate?.schema === 'v42_gate_status.v1'
    && gate?.run_id === workflow.runId
    && gate?.phase === 'prebuild'
    && (gate?.passed !== true || !['PASSED', 'PASSED_WITH_EXCEPTION'].includes(gate?.gate_status));
  return {
    ...workflow,
    nodes: workflow.nodes.map(node => node.stage === 'v42_docx' && !validPassingGate
      ? { ...node, uiStatus: { label: blocked ? 'V4.2 门禁阻断' : '等待 V4.2 生成前门禁', category: 'blocked', tone: 'danger' } }
      : node)
  };
}

export function dependencyReadiness(workflow, task) {
  const byId = new Map((workflow?.nodes || []).map(node => [node.id, node]));
  const dependencies = (task?.dependsOn || []).map(id => {
    const node = byId.get(id);
    const category = node ? statusOf(node).category : 'unknown';
    const state = ['completed', 'accepted'].includes(category) ? 'satisfied'
      : ['unknown', 'reconciling'].includes(category) ? 'uncertain'
      : ['failed', 'blocked', 'cancelled'].includes(category) ? 'failed' : 'waiting';
    return { id, title: node?.title || id, state, status: node ? statusOf(node).label : '节点缺失' };
  });
  return {
    dependencies,
    allSatisfied: dependencies.every(item => item.state === 'satisfied'),
    missing: dependencies.filter(item => item.state !== 'satisfied')
  };
}

export function snapshotFreshness(workflow, now = Date.now()) {
  if (!workflow) return { key: 'unavailable', label: '没有可信状态快照' };
  if (workflow.buildStatus === 'mismatch' || workflow.executionReady === false) {
    return { key: 'unknown', label: 'Controller 代码版本不匹配，工作流执行未验证' };
  }
  if (workflow.freshness !== 'confirmed_sync') return { key: 'unknown', label: '快照新鲜度未知' };
  const active = (workflow.nodes || []).some(node => ['running', 'claimed', 'reconciling', 'unknown'].includes(statusOf(node).category));
  const updated = Date.parse(workflow.updated || '');
  if (active && !Number.isFinite(updated)) return { key: 'unknown', label: '状态更新时间未知，Agent 当前情况未知' };
  if (active && updated > now + 60_000) return { key: 'unknown', label: '状态时间与本机时钟不一致' };
  if (active && Number.isFinite(updated) && now - updated > 60_000) {
    return { key: 'stale', label: '运行状态超过 60 秒无新提交，Agent 当前情况未知' };
  }
  return { key: 'fresh', label: '快照与已知提交一致' };
}

export function summarizeNodes(nodes = []) {
  const result = { all: nodes.length, completed: 0, accepted: 0, running: 0, waiting: 0, failed: 0, blocked: 0, reconciling: 0, unknown: 0, needs_input: 0, cancelled: 0, claimed: 0, review: 0 };
  nodes.forEach(node => { const category = statusOf(node).category; if (category in result) result[category] += 1; });
  result.attention = result.failed + result.blocked + result.reconciling + result.unknown;
  return result;
}

export function filterNodes(nodes = [], filter = 'all') {
  return nodes.filter(node => {
    const category = statusOf(node).category;
    if (filter === 'all') return true;
    if (filter === 'attention') return ['failed', 'blocked', 'reconciling', 'unknown', 'needs_input'].includes(category);
    if (filter === 'running') return ['running', 'claimed'].includes(category);
    if (filter === 'finished') return ['completed', 'accepted'].includes(category);
    return category === filter;
  });
}

export function assertBoundRun(snapshot, expectedRunId) {
  if (!expectedRunId) throw new Error('访问链接缺少 run_id，已停止读取。');
  if ((snapshot?.runId ?? snapshot?.run_id) !== expectedRunId) {
    throw new Error('Controller 返回的 run_id 与本页面绑定值不一致，已清除快照。');
  }
  return true;
}

export function localizedSummary(workflow) {
  const nodes = workflow?.nodes || [];
  const done = nodes.filter(node => ['completed', 'accepted'].includes(statusOf(node).category)).length;
  return `状态版本 ${workflow?.revision ?? '未知'} · ${done}/${nodes.length} 个节点已完成`;
}

export function localizedEventLabel(event) {
  if (typeof event !== 'string') {
    const action = localizedEventLabel(event?.action || event?.type || '执行事件');
    return event?.at ? `${action} · ${localizedDateTime(event.at)}` : action;
  }
  const translations = {
    claim: '认领', accepted: '通过', rejected: '未通过', complete: '提交结果', start: '开始',
    'agent-link': '关联 Agent', agent_link: '关联 Agent', fail: '失败', retry: '重试',
    'verify-deps': '依赖校验', dependency_unlocked: '依赖已解锁', review: '复核', rework: '返工',
    'patch-plan': '调整计划', cancel: '取消', resume: '恢复', reconcile: '对账', 'set-checkpoint': '保存检查点'
  };
  return event.split(' · ').map(part => translations[part] || part).join(' · ');
}

export function localizedDateTime(value) {
  if (value == null || value === '') return '未知';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '时间格式未知';
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
  }).format(date);
}

export function localizedSnapshotStatus(value) {
  if (value === 'published') return '已发布';
  if (value === 'idempotent') return '已确认';
  if (typeof value === 'string' && value.startsWith('lagging:')) return '发布滞后';
  return '未知';
}
