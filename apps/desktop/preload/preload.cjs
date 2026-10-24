const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('workflowV5', Object.freeze({
  getSnapshot: () => ipcRenderer.invoke('workflow:get-snapshot'),
  command: command => ipcRenderer.invoke('workflow:command', command),
  interaction: body => ipcRenderer.invoke('workflow:interaction', body),
  planDecision: body => ipcRenderer.invoke('workflow:plan-approval', body),
  onSnapshot: callback => { const listener = () => callback(); ipcRenderer.on('workflow:snapshot', listener); return () => ipcRenderer.removeListener('workflow:snapshot', listener); },
  onConnection: callback => { const listener = (_event, value) => callback(value); ipcRenderer.on('workflow:connection', listener); return () => ipcRenderer.removeListener('workflow:connection', listener); }
}));
