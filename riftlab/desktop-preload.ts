import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("riftlab", {
  request: (method: string, path: string, data?: unknown) => ipcRenderer.invoke("riftlab:request", method, path, data),
  credential: () => ipcRenderer.invoke("riftlab:credential"),
  selectArchive: () => ipcRenderer.invoke("riftlab:select-archive"),
  exportDirectory: () => ipcRenderer.invoke("riftlab:export-directory"),
});
