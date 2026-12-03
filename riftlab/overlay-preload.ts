import { contextBridge, ipcRenderer } from "electron";

// The overlay window only receives state pushed by the main process. It cannot make backend requests.
contextBridge.exposeInMainWorld("riftlabOverlay", {
  onState: (callback: (state: unknown) => void) => {
    ipcRenderer.removeAllListeners("overlay:state");
    ipcRenderer.on("overlay:state", (_event, state) => callback(state));
  },
  reportSize: (width: number, height: number) => ipcRenderer.send("overlay:size", width, height),
});
