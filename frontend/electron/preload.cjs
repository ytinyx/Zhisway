const { contextBridge, ipcRenderer } = require('electron')

const operations = ['bootstrap', 'pickWorkspace', 'reloadWorkspace', 'removeWorkspace', 'openWorkspaceFolder',
  'listModelProviders', 'discoverProviderModels', 'addModelProvider', 'updateModelProvider', 'removeModelProvider',
  'setDefaultModel', 'getWorkspace', 'listWorkspaceFiles',
  'pickWorkspaceDirectory', 'replaceWorkspaceDirectory', 'listSessions', 'createSession',
  'getSession', 'renameSession', 'setSessionArchived', 'deleteSession', 'startRun', 'getRun',
  'listFileCheckpoints', 'previewFileRewind', 'applyFileRewind',
  'subscribe', 'unsubscribe', 'approve', 'stop', 'runtime']
const bridge = Object.fromEntries(operations.map(name => [name, (...args) =>
  ipcRenderer.invoke('desktop:' + name, ...args)]))
bridge.onEvent = callback => {
  const listener = (_event, value) => callback(value)
  ipcRenderer.on('desktop:event', listener)
  return () => ipcRenderer.removeListener('desktop:event', listener)
}
contextBridge.exposeInMainWorld('zhisway', bridge)
