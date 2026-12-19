import { test, expect } from './controller-fixture.mjs';

const taskTitle = '浏览器状态展示任务';

test('missing run_id shows interruption and never exposes the available snapshot', async ({ page, controller }) => {
  await page.goto(controller.baseURL);

  await expect(page.getByRole('heading', { name: '工作流连接中断' })).toBeVisible();
  await expect(page.getByText('访问链接缺少 run_id，已停止读取。')).toBeVisible();
  await expect(page.getByText('链接未提供 run_id')).toBeVisible();
  await expect(page.getByText('没有可信状态快照')).toBeVisible();
  await expect(page.getByText(taskTitle, { exact: true })).toHaveCount(0);
});

test('normal connection shows the bound run, revision, role, stage and task detail', async ({ page, controller }) => {
  const initialView = await controller.request('/view');
  await page.goto(`${controller.baseURL}/?run_id=${controller.runId}`);

  await expect(page.locator('.workspace-heading h1')).toHaveText('V5.4 Edge 自动化验收临时工作流');
  await expect(page.locator('.run-short')).toContainText(controller.runId.slice(0, 8));
  await expect(page.locator('.plan-version')).toContainText(`状态版本 ${initialView.revision}`);
  await expect(page.locator('[data-node-id="browser-state"]')).toContainText('状态展示阶段 · E2E 状态核验员');

  await page.locator('[data-node-id="browser-state"]').click();
  const details = page.getByRole('complementary', { name: '节点详情' });
  await expect(details).toBeVisible();
  await expect(details).toContainText('E2E 状态核验员');
  await expect(details).toContainText('状态展示阶段');
  await expect(details).toContainText('验证隔离 run 的标识、revision、角色、阶段与任务说明。');

  await page.getByRole('button', { name: '连接详情' }).click();
  const connection = page.getByRole('dialog', { name: 'Controller 连接状态' });
  await expect(connection).toContainText(controller.runId);
  await expect(connection.locator('.connection-list dd').nth(2)).toHaveText(String(initialView.revision));
});

test('a ready V4.2 DOCX node is displayed as blocked when its run-bound prebuild gate is blocked', async ({ page, controller }) => {
  await page.route('**/view', async route => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.nodes[0].stage = 'v42_docx';
    payload.nodes[0].status = 'ready';
    payload.nodes[0].rawStatus = '就绪';
    payload.checkpoint = { operator_summary: JSON.stringify({
      schema: 'v42_gate_status.v1', run_id: controller.runId,
      phase: 'prebuild', passed: false, gate_status: 'BLOCKED'
    }) };
    await route.fulfill({ response, json: payload });
  });
  await page.goto(`${controller.baseURL}/?run_id=${controller.runId}`);
  await expect(page.locator('[data-node-id="browser-state"]')).toContainText('V4.2 门禁阻断');
});

test('automatically refreshes the visible revision after a Controller commit', async ({ page, controller }) => {
  const initialView = await controller.request('/view');
  await page.goto(`${controller.baseURL}/?run_id=${controller.runId}`);
  await expect(page.locator('.plan-version')).toContainText(`状态版本 ${initialView.revision}`);

  await controller.approveTestPlan();
  const receipt = await controller.claimTask();
  expect(receipt.status).toBe('进行中');

  await expect(page.locator('.plan-version')).toContainText(`状态版本 ${initialView.revision + 1}`, { timeout: 10_000 });
  await expect(page.locator('[data-node-id="browser-state"]')).toHaveAttribute('data-status', '进行中');
});

test('safe Controller shutdown clears the old snapshot and shows disconnection', async ({ page, controller }) => {
  await page.goto(`${controller.baseURL}/?run_id=${controller.runId}`);
  await expect(page.locator('.workspace-heading h1')).toHaveText('V5.4 Edge 自动化验收临时工作流');
  await expect(page.getByText(taskTitle, { exact: true })).toBeVisible();

  await controller.stop();

  await expect(page.getByRole('heading', { name: '工作流连接中断' })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText('Controller 连接失败或已停止；旧快照已清除。')).toBeVisible();
  await expect(page.getByText('没有可信状态快照')).toBeVisible();
  await expect(page.locator('.app-shell')).toHaveCount(0);
  await expect(page.locator('.connection-bound code')).toHaveText(controller.runId);
});
