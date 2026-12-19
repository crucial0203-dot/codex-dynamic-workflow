const { app, BrowserWindow, ipcMain, Menu, Tray, nativeImage } = require('electron');
const { spawn } = require('node:child_process');
const path = require('node:path');
const crypto = require('node:crypto');
const fs = require('node:fs');

const root = path.resolve(__dirname, '../../..');
const renderer = path.join(root, 'apps', 'desktop', 'renderer');
const controllerScript = path.join(root, 'controller', 'service.py');
const runDir = path.join(root, 'runs', `isolated-${new Date().toISOString().replace(/[:.]/g, '-')}`);
const token = crypto.randomBytes(32).toString('base64url');
let controller;
let endpoint;
let mainWindow;
let tray;
let exiting = false;
let lastView = null;

function writeLog(message) {
  try { fs.appendFileSync(path.join(root, 'evidence', 'desktop-main.log'), `${new Date().toISOString()} ${message}\n`, 'utf8'); } catch {}
}

function startController() {
  return new Promise((resolve, reject) => {
    const python = process.env.V5_PYTHON || 'python';
    controller = spawn(python, ['-u', controllerScript, '--run-dir', runDir, '--port', '0', '--token', token], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    controller.stdout.setEncoding('utf8').on('data', chunk => {
      stdout += chunk;
      const lines = stdout.split(/\r?\n/); stdout = lines.pop() || '';
      for (const line of lines) {
        try {
          const msg = JSON.parse(line);
          if (msg.event === 'READY') { endpoint = `http://127.0.0.1:${msg.port}`; writeLog(`controller-ready run=${msg.run_id} pid=${msg.pid} mutex=${msg.mutex}`); resolve(msg); }
          else if (msg.event === 'ERROR') { writeLog(`controller-error ${msg.message}`); reject(new Error(msg.message)); }
        } catch { writeLog(`controller-output ${line.slice(0, 300)}`); }
      }
    });
    controller.stderr.setEncoding('utf8').on('data', chunk => writeLog(`controller-stderr ${chunk.trim().slice(0, 500)}`));
    controller.once('error', reject);
    controller.once('exit', (code, signal) => { writeLog(`controller-exit code=${code} signal=${signal}`); endpoint = null; if (!exiting && mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('workflow:connection', { connected: false }); });
    setTimeout(() => { if (!endpoint) reject(new Error('Controller startup timed out')); }, 15000).unref();
  });
}

async function request(pathname, method = 'GET', body) {
  if (!endpoint) throw new Error('Controller disconnected');
  const response = await fetch(`${endpoint}${pathname}`, { method, headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(30000) });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || value.error?.message || `Controller HTTP ${response.status}`);
  return value;
}

function createWindow() {
  mainWindow = new BrowserWindow({ width: 1480, height: 920, minWidth: 1024, minHeight: 680, backgroundColor: '#10131b', title: 'Codex Dynamic Workflow V5.0', webPreferences: { preload: path.join(__dirname, '../preload/preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true } });
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  mainWindow.webContents.on('will-navigate', event => event.preventDefault());
  mainWindow.on('close', event => { if (!exiting) { event.preventDefault(); mainWindow.hide(); writeLog('window-hidden controller-kept-alive=true'); } });
  if (process.env.VITE_DEV_SERVER_URL) mainWindow.loadURL(process.env.VITE_DEV_SERVER_URL);
  else mainWindow.loadFile(path.join(renderer, 'dist', 'index.html'));
  mainWindow.webContents.on('did-finish-load', () => mainWindow.webContents.send('workflow:connection', { connected: !!endpoint }));
}

function createTray() {
  const icon = nativeImage.createFromDataURL('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Y2kAAAAASUVORK5CYII=');
  tray = new Tray(icon);
  tray.setToolTip('Codex Dynamic Workflow V5.0');
  tray.setContextMenu(Menu.buildFromTemplate([{ label: '显示工作流面板', click: () => mainWindow?.show() }, { type: 'separator' }, { label: '退出并停止隔离 Controller', click: () => { exiting = true; app.quit(); } }]));
  tray.on('click', () => mainWindow?.show());
}

ipcMain.handle('workflow:get-snapshot', async () => {
  try { lastView = await request('/view'); return lastView; }
  catch (error) { lastView = null; return { ok: false, error: { kind: 'disconnected', message: error.message }, runId: null }; }
});
ipcMain.handle('workflow:command', async (_event, command) => {
  const allowed = new Set(['verify-deps', 'start', 'claim', 'complete', 'block', 'fail', 'rework', 'retry', 'agent-link', 'review', 'resume', 'reconcile', 'cancel', 'set-checkpoint']);
  if (!command || !allowed.has(command.action) || typeof command.command_id !== 'string' || typeof command.run_id !== 'string') throw new Error('Rejected IPC command schema');
  return request('/command', 'POST', command);
});
ipcMain.handle('workflow:interaction', async (_event, body) => {
  if (!body || typeof body.request_id !== 'string' || !['plan', 'node_input'].includes(body.kind) || !['approved', 'rejected', 'modified', 'cancelled', 'closed'].includes(body.outcome)) throw new Error('Rejected IPC interaction schema');
  return request('/interaction', 'POST', body);
});
ipcMain.handle('workflow:plan-approval', async (_event, body) => {
  if (!body || typeof body.request_id !== 'string' || typeof body.run_id !== 'string' || !Number.isInteger(body.plan_version) || typeof body.plan_sha256 !== 'string' || !['approved', 'rejected', 'modified', 'closed'].includes(body.outcome) || typeof body.comment !== 'string') throw new Error('Rejected IPC plan approval schema');
  return request('/plan-approval', 'POST', body);
});

app.whenReady().then(async () => {
  try { await startController(); createWindow(); createTray(); setInterval(async () => { try { lastView = await request('/view'); mainWindow?.webContents.send('workflow:snapshot'); } catch { lastView = null; mainWindow?.webContents.send('workflow:connection', { connected: false }); } }, 1200); }
  catch (error) { writeLog(`startup-failed ${error.stack || error}`); app.quit(); }
});

app.on('before-quit', () => { exiting = true; if (controller && !controller.killed) controller.kill(); });
app.on('window-all-closed', () => { /* tray owns lifecycle; panel close never quits */ });
app.on('activate', () => { if (mainWindow) mainWindow.show(); else createWindow(); });
