const { contextBridge, ipcRenderer } = require('electron')

const operations = ['bootstrap', 'pickWorkspace', 'reloadWorkspace', 'removeWorkspace', 'openWorkspaceFolder',
  'listModelProviders', 'discoverProviderModels', 'addModelProvider', 'updateModelProvider', 'removeModelProvider',
  'setDefaultModel', 'getWorkspace', 'listWorkspaceFiles', 'listRuntimeLogs', 'listRunTraces', 'getRunTrace',
  'listToolSettings', 'setToolEnabled', 'listMcpSettings', 'addMcpServer', 'setMcpEnabled',
  'listSkillSettings', 'previewSkill', 'installSkill', 'discardSkillPreview', 'listSubagents', 'getTeam', 'teamAction', 'wakeTeam',
  'pickWorkspaceDirectory', 'replaceWorkspaceDirectory', 'listSessions', 'createSession',
  'getSession', 'listSideChats', 'createSideChat', 'renameSession', 'setSessionArchived', 'deleteSession', 'startRun', 'getRun',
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
