import QtQuick
import Quickshell
import Quickshell.Io

Item {
    id: root
    property var shell: null
    property var manifest: null
    readonly property string controller: decodeURIComponent(Qt.resolvedUrl("stagehand-service").toString().replace(/^file:\/\//, ""))

    property string mode: "off"
    property string activeState: "unknown"
    property bool mediaExempt: true
    property bool chromiumConnected: false
    property var monitors: []
    property int throttledCount: 0
    property int frozenCount: 0
    property var timers: ({ lowUtilMinutes: 10, freezeMinutes: 15 })
    property var apps: []
    property var urls: []
    property string error: ""
    property bool initialized: false
    readonly property bool busy: control.running || activeState === "activating" || activeState === "deactivating"

    function setMode(next) {
        if (!["auto", "gaming", "off"].includes(next)) return "invalid mode";
        if (busy) return "busy";
        error = "";
        control.command = ["/usr/bin/python3", controller, next];
        control.running = true;
        return "requested " + next;
    }

    function cycle() {
        return setMode(mode === "auto" ? "gaming" : mode === "gaming" ? "off" : "auto");
    }

    function _sendRpc(payload) {
        if (rpcProc.running) return false;
        error = "";
        rpcProc.command = ["/usr/bin/python3", controller, "rpc", JSON.stringify(payload)];
        rpcProc.running = true;
        return true;
    }

    function toggleExempt(targetType, key) {
        return _sendRpc({ cmd: "toggle_exempt", targetType: targetType, key: key });
    }

    function togglePin(targetType, key) {
        return _sendRpc({ cmd: "toggle_pin", targetType: targetType, key: key });
    }

    function setMediaExempt(enabled) {
        return _sendRpc({ cmd: "set_media_exempt", enabled: !!enabled });
    }

    function reloadConfig() {
        return _sendRpc({ cmd: "reload_config" });
    }

    function editConfig() {
        if (!editor.running) {
            error = "";
            editor.running = true;
        }
    }

    function acceptState(line) {
        try {
            const state = JSON.parse(line);
            mode = typeof state.mode === "string" ? state.mode : "off";
            activeState = typeof state.activeState === "string" ? state.activeState : "unknown";
            mediaExempt = state.mediaExempt !== undefined ? !!state.mediaExempt : true;
            chromiumConnected = !!state.chromiumConnected;
            monitors = Array.isArray(state.monitors) ? state.monitors : [];
            throttledCount = Number(state.throttledCount || 0);
            frozenCount = Number(state.frozenCount || 0);
            timers = state.timers || ({ lowUtilMinutes: 10, freezeMinutes: 15 });
            apps = Array.isArray(state.apps) ? state.apps : [];
            urls = Array.isArray(state.urls) ? state.urls : [];
            if (!initialized) {
                initialized = true;
                if (activeState === "inactive" || activeState === "failed") {
                    setMode("auto");
                }
            }
        } catch (e) {
            error = String(e);
        }
    }

    Process {
        id: observer
        command: ["/usr/bin/python3", root.controller, "observe"]
        running: true
        stdout: SplitParser { onRead: function(line) { root.acceptState(line); } }
        stderr: SplitParser { onRead: function(line) { root.error = line; } }
        onExited: {
            root.initialized = false;
            root.error = "Stagehand observer stopped; re-enable plugin to reconnect.";
        }
    }

    Process {
        id: control
        stderr: SplitParser { onRead: function(line) { root.error = line; } }
    }

    Process {
        id: rpcProc
        stderr: SplitParser { onRead: function(line) { root.error = line; } }
    }

    Process {
        id: editor
        command: ["/usr/bin/python3", root.controller, "edit-config"]
        stderr: SplitParser { onRead: function(line) { root.error = line; } }
    }

    IpcHandler {
        target: "thelaggingway.stagehand"
        function cycle(): string { return root.cycle(); }
        function auto(): string { return root.setMode("auto"); }
        function gaming(): string { return root.setMode("gaming"); }
        function off(): string { return root.setMode("off"); }
        function edit(): void { root.editConfig(); }
        function reload(): void { root.reloadConfig(); }
        function status(): string {
            return JSON.stringify({
                mode: root.mode,
                activeState: root.activeState,
                mediaExempt: root.mediaExempt,
                chromiumConnected: root.chromiumConnected,
                throttledCount: root.throttledCount,
                frozenCount: root.frozenCount,
                apps: root.apps,
                urls: root.urls,
            });
        }
    }

    Component.onDestruction: Quickshell.execDetached(["systemctl", "--user", "stop", "stagehand.service"])
}
