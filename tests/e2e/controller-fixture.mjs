import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test as base } from '@playwright/test';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PYTHON = process.env.PYTHON || 'python';

function planForTest() {
  return {
    objective: 'V5.4 Edge 自动化验收临时工作流',
    limits: { max_parallel_tasks: 1, max_attempts_per_task: 1 },
    tasks: [{
      task_id: 'browser-state',
      title: '浏览器状态展示任务',
      stage: '状态展示阶段',
      role: 'E2E 状态核验员',
      detail: '验证隔离 run 的标识、revision、角色、阶段与任务说明。',
      depends_on: [],
      acceptance_criteria: [{
        criterion_id: 'view-fields-visible',
        description: '页面显示当前临时 Controller 快照字段。',
        required: true
      }]
    }]
  };
}

function isRunning(child) {
  return child && child.exitCode === null && child.signalCode === null;
}

function waitForExit(child, timeoutMs) {
  if (!isRunning(child)) return Promise.resolve(true);
  return new Promise(resolve => {
    const onExit = () => {
      clearTimeout(timer);
      resolve(true);
    };
    const timer = setTimeout(() => {
      child.removeListener('exit', onExit);
      resolve(false);
    }, timeoutMs);
    child.once('exit', onExit);
  });
}

class TestController {
  constructor(runRoot, child, ready, token, stdout, stderr) {
    this.runRoot = runRoot;
    this.child = child;
    this.ready = ready;
    this.runId = ready.run_id;
    this.pid = ready.pid;
    this.port = ready.port;
    this.baseURL = `http://127.0.0.1:${ready.port}`;
    this.token = token;
    this.stdout = stdout;
    this.stderr = stderr;
    this.stopPromise = null;
    this.stopMode = 'not-stopped';
    this.stopWarning = null;
  }

  async request(route, { method = 'GET', body } = {}) {
    const response = await fetch(`${this.baseURL}${route}`, {
      method,
      headers: {
        Authorization: `Bearer ${this.token}`,
        ...(method === 'POST' ? { Origin: this.baseURL, 'Content-Type': 'application/json' } : {})
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) })
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(`${method} ${route} returned HTTP ${response.status}: ${JSON.stringify(payload)}`);
    return payload;
  }

  async approveTestPlan() {
    const approval = await this.request('/plan-approval');
    const identity = {
      request_id: approval.request_id,
      run_id: approval.run_id,
      plan_version: approval.plan_version,
      plan_sha256: approval.plan_sha256
    };
    await this.request('/plan-approval', {
      method: 'POST',
      body: { ...identity, outcome: 'approved', comment: 'Disposable Playwright fixture only; no Agent is dispatched.' }
    });
    await this.request('/plan-approval/consume', { method: 'POST', body: identity });
  }

  async claimTask() {
    const view = await this.request('/view');
    return this.request('/command', {
      method: 'POST',
      body: {
        schema_version: 1,
        command_id: randomUUID(),
        run_id: this.runId,
        plan_version: view.planVersion,
        task_id: 'browser-state',
        action: 'claim',
        expected_revision: view.revision,
        issued_at: new Date().toISOString(),
        data: {}
      }
    });
  }

  async stop() {
    if (this.stopPromise) return this.stopPromise;
    this.stopPromise = (async () => {
      if (!isRunning(this.child)) {
        this.stopMode = 'already-exited';
        return;
      }

      try {
        const response = await fetch(`${this.baseURL}/shutdown`, {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${this.token}`,
            Origin: this.baseURL,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({ run_id: this.runId, pid: this.pid })
        });
        if (response.status !== 202) {
          throw new Error(`Controller rejected test shutdown with HTTP ${response.status}: ${await response.text()}`);
        }
        if (await waitForExit(this.child, 5000)) {
          this.stopMode = 'authenticated-shutdown';
          return;
        }
        this.stopWarning = 'Authenticated shutdown was accepted but the exact child process did not exit within 5 seconds.';
      } catch (error) {
        this.stopWarning = `Authenticated shutdown failed: ${error.message}`;
      }

      if (isRunning(this.child)) {
        // The fallback is scoped to the exact child process spawned by this fixture.
        try { this.child.kill(); } catch (error) {
          this.stopWarning = `${this.stopWarning || ''} Exact-child termination failed: ${error.message}`.trim();
        }
        await waitForExit(this.child, 3000);
      }
      if (isRunning(this.child)) {
        throw new Error(`Could not stop isolated Controller PID ${this.pid}; preserve its run directory at ${this.runRoot}. ${this.stopWarning || ''}`);
      }
      this.stopMode = 'exact-child-termination-fallback';
    })();
    return this.stopPromise;
  }

  async attachLogs(testInfo) {
    await testInfo.attach('isolated-controller-log', {
      body: JSON.stringify({ run_id: this.runId, pid: this.pid, port: this.port, stop_mode: this.stopMode, stop_warning: this.stopWarning, stdout: this.stdout(), stderr: this.stderr() }, null, 2),
      contentType: 'application/json'
    });
  }
}

async function startController(testInfo) {
  const runRoot = path.join(ROOT, 'test-tmp', 'playwright-e2e', `${testInfo.workerIndex}-${randomUUID()}`);
  const runDir = path.join(runRoot, 'run');
  const planPath = path.join(runRoot, 'plan.json');
  const tokenPath = path.join(runDir, 'controller-token.txt');
  const token = randomUUID() + randomUUID();
  let child;
  let startupTimeout;
  let output = '';
  let errorOutput = '';
  let fixture;
  try {
    await fs.mkdir(runRoot, { recursive: true });
    await fs.mkdir(runDir, { recursive: true });
    await fs.writeFile(planPath, JSON.stringify(planForTest(), null, 2), 'utf8');
    await fs.writeFile(tokenPath, token, 'utf8');

    child = spawn(PYTHON, [
      '-u', path.join(ROOT, 'controller', 'service.py'),
      '--run-dir', runDir,
      '--port', '0',
      '--token-file', tokenPath,
      '--plan', planPath,
      '--serve-ui'
    ], { cwd: ROOT, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });

    let pendingLine = '';
    let readyValue;
    let readyResolve;
    let readyReject;
    const readyPromise = new Promise((resolve, reject) => { readyResolve = resolve; readyReject = reject; });
    startupTimeout = setTimeout(() => readyReject(new Error(`Controller startup timed out. stdout=${output} stderr=${errorOutput}`)), 20_000);
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      output += chunk;
      pendingLine += chunk;
      const lines = pendingLine.split(/\r?\n/);
      pendingLine = lines.pop() || '';
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const event = JSON.parse(line);
          if (event.event === 'READY') {
            readyValue = event;
            readyResolve(event);
          } else if (event.event === 'ERROR') {
            readyReject(new Error(`Controller startup failed: ${event.message}`));
          }
        } catch { /* A partial stdout chunk may not contain a complete JSON line yet. */ }
      }
    });
    child.stderr.on('data', chunk => { errorOutput += chunk; });
    child.once('error', error => readyReject(error));
    child.once('exit', (code, signal) => {
      if (!readyValue) readyReject(new Error(`Controller exited before READY (code=${code}, signal=${signal}). stdout=${output} stderr=${errorOutput}`));
    });

    const ready = await readyPromise;
    clearTimeout(startupTimeout);
    startupTimeout = undefined;
    if (ready.pid !== child.pid || !ready.run_id || !Number.isInteger(ready.port) || ready.port <= 0) {
      throw new Error(`Controller READY identity is invalid: child=${child.pid}, ready=${JSON.stringify(ready)}`);
    }
    fixture = new TestController(runRoot, child, ready, token, () => output, () => errorOutput);
    await fixture.request('/health');
    return fixture;
  } catch (error) {
    if (startupTimeout) clearTimeout(startupTimeout);
    if (isRunning(child)) {
      try { child.kill(); } catch { /* Preserve the directory if the exact child cannot be stopped. */ }
      await waitForExit(child, 3000);
    }
    if (isRunning(child)) {
      if (fixture) await fixture.attachLogs(testInfo);
      throw new Error(`Failed to start isolated Controller and could not stop its exact child PID ${child.pid}; preserved test directory ${runRoot}.`, { cause: error });
    }
    await fs.rm(runRoot, { recursive: true, force: true });
    throw error;
  }
}

export const test = base.extend({
  controller: async ({}, use, testInfo) => {
    const controller = await startController(testInfo);
    try {
      await use(controller);
    } finally {
      let stopError;
      try { await controller.stop(); } catch (error) { stopError = error; }
      try {
        await controller.attachLogs(testInfo);
      } finally {
        if (!isRunning(controller.child)) await fs.rm(controller.runRoot, { recursive: true, force: true });
      }
      if (isRunning(controller.child)) {
        throw new Error(`Isolated Controller PID ${controller.pid} is still alive; preserved run directory ${controller.runRoot}.`, { cause: stopError });
      }
      if (stopError) throw stopError;
    }
  }
});

export { expect } from '@playwright/test';
