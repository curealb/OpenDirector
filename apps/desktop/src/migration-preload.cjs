const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('migration', {
  action: (name, value) => ipcRenderer.invoke('migration:action', name, value),
  opened: callback => ipcRenderer.on('migration:opened', (_event, value) => callback(value)),
  locale: callback => ipcRenderer.on('migration:locale', (_event, value) => callback(value)),
  closing: callback => ipcRenderer.on('migration:closing', () => callback()),
});
