import { writeFile } from "node:fs/promises";

import { dirname, join, resolve } from "node:path";

import { BrowserWindow, Menu, app, screen } from "electron";

import { MENU_OPENED_CHANNEL } from "../shared/ipc-contract";
import { cancelAll } from "./assistant";
import { forwardSidecarState, lockSource, registerIpc } from "./ipc";
import { writeLogLine } from "./log";
import { buildMenu } from "./menu";
import { forgetShownOnLoad, onMenuState } from "./menuState";
import { followOpenRobot } from "./outsideEdit";
import {
  registerRendererProtocol,
  registerRendererScheme,
  rendererUrl,
} from "./renderer-protocol";
import { applySecurity } from "./security";
import { killTerminal } from "./terminal";
import { startSidecar, stopSidecar } from "./sidecar";
import { loadBounds, saveBounds, windowOptions } from "./window-options";

registerRendererScheme();

// Reveal Logs opens this file, so write it (startup line below) and log what would
// otherwise vanish silently.
const log = (line: string): void => {
  try { writeLogLine(line); } catch { /* logging must never take the app down */ }
};
process.on("unhandledRejection", (reason) => {
  log(`unhandledRejection: ${reason instanceof Error ? (reason.stack ?? reason.message) : String(reason)}`);
});

function createWindow(hidden: boolean, onRendererLoaded?: () => void): BrowserWindow {
  const boundsFile = join(app.getPath("userData"), "window.json");
  const bounds = hidden ? undefined : loadBounds(boundsFile, screen.getAllDisplays().map((d) => d.workArea));
  const win = new BrowserWindow(windowOptions(hidden, bounds));
  win.on("close", () => saveBounds(boundsFile, win.getNormalBounds()));
  let rendererLoadFailed = false;
  if (onRendererLoaded) {
    // did-finish-load also fires for Electron's error page.  Observe failure before
    // beginning the load, then accept the finish event only for the real renderer.
    win.webContents.once("did-fail-load", () => {
      rendererLoadFailed = true;
    });
    win.webContents.once("did-finish-load", () => {
      if (!rendererLoadFailed) onRendererLoaded();
    });
  }
  forgetShownOnLoad(win.webContents);
  void win.loadURL(rendererUrl());
  // Push every sidecar state change to this window (FailureBanner/CheckFace's
  // side of the same bridge that "sidecar:state"/"sidecar:restart" answer on request).
  const stopForwarding = forwardSidecarState(win);
  win.once("closed", () => { stopForwarding(); killTerminal(); });
  return win;
}

void app
  .whenReady()
  .then(() => {
    log("app started");
    const readyFile = process.env.LOCKWIRE_GATE_READY_FILE;
    const hidden = Boolean(readyFile);
    // Before ready,: the dock icon must never bounce, even for an instant.
    if (hidden && process.platform === "darwin") app.dock?.hide();
    applySecurity();
    registerRendererProtocol();
    registerIpc();
    Menu.setApplicationMenu(buildMenu());
    // A change to the open lockfile (or its model) from outside the app refreshes the page like an undo does.
    followOpenRobot({
      push: (contract) => { for (const w of BrowserWindow.getAllWindows()) if (!w.isDestroyed()) w.webContents.send(MENU_OPENED_CHANNEL, { stepped: contract, outside: true }); },
      modelOf: (lock) => { const src = lockSource(lock); return src ? resolve(dirname(lock), src) : undefined; },
    });
    onMenuState(() => Menu.setApplicationMenu(buildMenu())); // an open or a recent-list change rebuilds the menu
    startSidecar();
    createWindow(hidden, readyFile ? () => void writeFile(readyFile, "") : undefined);
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow(hidden);
    });
  })
  .catch((error: unknown) => {
    console.error(error instanceof Error ? error.message : String(error));
    app.quit();
  });

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});

// The prompt-teardown half (the pipe close is the orphan-proofing half,
// unaffected by this handler): stop the sidecar before this process actually exits,
// on every quit path -- clean quit, quit-from-dock, Cmd+Q, app.quit().
app.on("before-quit", () => {
  cancelAll();
  stopSidecar();
  killTerminal();
});
