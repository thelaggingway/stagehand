// Stagehand Chromium MV3 Companion
// Bridges open tabs & --app web-app windows to the local Stagehand daemon
// over Chrome Native Messaging (zero open TCP ports).

const HOST_NAME = "com.thelaggingway.stagehand";
let port = null;
let syncTimer = null;

function extractDomain(rawUrl) {
  if (!rawUrl) return "";
  try {
    const parsed = new URL(rawUrl);
    if (!["http:", "https:"].includes(parsed.protocol)) return "";
    return parsed.hostname.replace(/^www\./i, "").toLowerCase();
  } catch {
    return "";
  }
}

function connect() {
  if (port) return;
  try {
    port = chrome.runtime.connectNative(HOST_NAME);
  } catch (err) {
    console.warn("Stagehand: native host connect failed:", err);
    port = null;
    return;
  }

  port.onMessage.addListener((msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "chromium_commands" && Array.isArray(msg.commands)) {
      handleCommands(msg.commands);
    } else if (msg.type === "daemon_connected" && msg.connected) {
      scheduleSync(100);
    }
  });

  port.onDisconnect.addListener(() => {
    const err = chrome.runtime.lastError;
    if (err) console.warn("Stagehand: native host disconnected:", err.message);
    port = null;
  });

  scheduleSync(50);
}

async function handleCommands(commands) {
  for (const item of commands) {
    const tabId = item && typeof item.tabId === "number" ? item.tabId : -1;
    const action = item && typeof item.action === "string" ? item.action : "";
    if (tabId < 0) continue;

    try {
      const tab = await chrome.tabs.get(tabId);
      if (!tab) continue;

      if (action === "discard" || action === "freeze") {
        // Never discard an audible tab if Chromium itself knows it's playing audio.
        if (tab.audible) continue;
        if (!tab.discarded) {
          // Disable autoDiscardable=false overrides, then discard cleanly.
          // (MV3 exposes chrome.tabs.discard natively without debugger banners.)
          await chrome.tabs.discard(tabId);
        }
      } else if (action === "unfreeze") {
        // Reload discarded tabs only if they are active/visible; otherwise leave lazy.
        if (tab.discarded && tab.active) {
          await chrome.tabs.reload(tabId);
        }
      }
    } catch {
      // Tab may have closed or be a protected chrome:// page; ignore safely.
    }
  }
  scheduleSync(250);
}

async function pushTabs() {
  if (!port) {
    connect();
    if (!port) return;
  }
  try {
    const tabs = await chrome.tabs.query({});
    const payload = [];
    for (const t of tabs) {
      const domain = extractDomain(t.url || t.pendingUrl || "");
      if (!domain) continue;
      payload.push({
        tabId: t.id,
        windowId: t.windowId,
        url: t.url || t.pendingUrl || "",
        domain,
        title: t.title || domain,
        audible: Boolean(t.audible),
        active: Boolean(t.active),
        frozen: Boolean(t.frozen),
        discarded: Boolean(t.discarded),
      });
    }
    port.postMessage({ cmd: "chromium_tabs", tabs: payload });
  } catch (err) {
    console.warn("Stagehand: failed to sync tabs:", err);
  }
}

function scheduleSync(delayMs = 200) {
  if (syncTimer) clearTimeout(syncTimer);
  syncTimer = setTimeout(() => {
    syncTimer = null;
    pushTabs();
  }, delayMs);
}

// Keep service worker responsive to tab & window lifecycle changes
chrome.tabs.onCreated.addListener(() => scheduleSync());
chrome.tabs.onRemoved.addListener(() => scheduleSync());
chrome.tabs.onActivated.addListener(() => scheduleSync());
chrome.tabs.onUpdated.addListener((_id, changeInfo) => {
  if (
    "url" in changeInfo ||
    "audible" in changeInfo ||
    "discarded" in changeInfo ||
    "frozen" in changeInfo ||
    changeInfo.status === "complete"
  ) {
    scheduleSync();
  }
});
chrome.windows.onFocusChanged.addListener(() => scheduleSync());

// Periodic keepalive alarm so MV3 reconnects cleanly if the daemon restarts
chrome.alarms.create("stagehand-keepalive", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "stagehand-keepalive") {
    connect();
    pushTabs();
  }
});

connect();
