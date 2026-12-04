import { contextBridge, ipcRenderer } from "electron";

// The renderer gets data, connection state and a narrow set of actions. Tokens, passwords after submission,
// and the Riot key never cross this bridge; the main process validates every call.
contextBridge.exposeInMainWorld("riftlab", {
  request: (method: string, path: string, data?: unknown) => ipcRenderer.invoke("riftlab:request", method, path, data),
  remote: (method: string, path: string, data?: unknown) => ipcRenderer.invoke("riftlab:remote", method, path, data),
  connection: () => ipcRenderer.invoke("riftlab:connection"),
  connectionAction: (action: string, args?: Record<string, unknown>) => ipcRenderer.invoke("riftlab:connection-action", action, args ?? {}),
  onConnection: (listener: (state: unknown) => void) => {
    const handler = (_event: unknown, state: unknown) => listener(state);
    ipcRenderer.on("riftlab:connection", handler);
    return () => ipcRenderer.removeListener("riftlab:connection", handler);
  },
  credential: () => ipcRenderer.invoke("riftlab:credential"),
  selectArchive: () => ipcRenderer.invoke("riftlab:select-archive"),
  exportDirectory: () => ipcRenderer.invoke("riftlab:export-directory"),
  overlayPreview: (on: boolean) => ipcRenderer.invoke("riftlab:overlay-preview", on),
  displays: () => ipcRenderer.invoke("riftlab:displays"),
  overlayStatus: () => ipcRenderer.invoke("riftlab:overlay-status"),
});
