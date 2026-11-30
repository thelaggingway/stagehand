import QtQuick
import QtQuick.Layouts
import qs.Ui
import qs.Commons as Commons

BarWidget {
    id: root
    moduleName: "thelaggingway.stagehand"
    property var shell: null
    property var service: null

    function resolveService() {
        const s = shell ? shell.serviceFor(moduleName) : (bar && bar.shell ? bar.shell.serviceFor(moduleName) : null);
        if (s) service = s;
    }

    Component.onCompleted: resolveService()
    onShellChanged: resolveService()
    onBarChanged: resolveService()
    onPopoutOpenChanged: if (popoutOpen && !service) resolveService()

    Timer {
        interval: 250
        repeat: true
        running: root.service === null
        onTriggered: root.resolveService()
    }

    readonly property string mode: service ? service.mode : "off"
    readonly property int throttledCount: service ? service.throttledCount : 0
    readonly property int frozenCount: service ? service.frozenCount : 0
    readonly property int managedActiveCount: throttledCount + frozenCount
    readonly property bool showCounts: root.setting("showCounts", true)
    property bool popoutOpen: false

    implicitWidth: button.implicitWidth
    implicitHeight: barSize

    function formatHidden(seconds) {
        const s = Number(seconds || 0);
        if (s < 60) return s + "s";
        const m = Math.floor(s / 60);
        return m + "m";
    }

    function stageLabel(item) {
        if (item.exempt) {
            if (item.exemptReason === "terminal") return "Terminal";
            if (item.exemptReason === "media") return "Media";
            if (item.exemptReason === "pinned") return "Pinned";
            return "Exempt";
        }
        if (item.stage === "visible") return "Visible";
        if (item.stage === "low_util") return "Low-Util";
        if (item.stage === "frozen") return "Frozen";
        if (item.stage === "hidden") return "Hidden " + formatHidden(item.hiddenSeconds);
        return item.stage || "";
    }

    function stageTint(item) {
        if (item.exempt) return "#7aa2f7";
        if (item.stage === "frozen") return "#bb9af7";
        if (item.stage === "low_util") return "#e0af68";
        if (item.stage === "visible") return "#9ece6a";
        return root.bar ? root.bar.foreground : "#a9b1d6";
    }

    WidgetButton {
        id: button
        bar: root.bar
        hasVisualContent: true
        labelVisible: false
        fixedHeight: root.barSize
        fixedWidth: root.showCounts && root.managedActiveCount > 0 ? root.barSize + 22 : root.barSize
        dimmed: root.mode === "off"
        tooltipText: "Stagehand — " + (root.mode === "auto" ? "Auto (Multi-Monitor)" : root.mode === "gaming" ? "Gaming Mode" : "Off")
            + "\nLow-Util: " + root.throttledCount + " · Frozen: " + root.frozenCount
            + "\nClick: open live exemptions · Right-click: edit config"
            + (root.service && root.service.error ? "\n" + root.service.error : "")

        onPressed: function(buttonCode) {
            if (buttonCode === Qt.RightButton) {
                if (root.service) root.service.editConfig();
            } else if (buttonCode === Qt.LeftButton) {
                root.popoutOpen = !root.popoutOpen;
            }
        }

        Row {
            anchors.centerIn: parent
            spacing: 4

            // Clean geometric multi-screen stage glyph (follows bar foreground)
            Item {
                width: 16
                height: 16
                anchors.verticalCenter: parent.verticalCenter

                Row {
                    anchors.centerIn: parent
                    spacing: 2
                    Repeater {
                        model: 3
                        Rectangle {
                            required property int index
                            width: 4
                            height: index === 1 ? 12 : 9
                            radius: 1
                            anchors.verticalCenter: parent.verticalCenter
                            color: root.mode === "gaming"
                                ? "#e0af68"
                                : root.mode === "off"
                                    ? (root.bar ? root.bar.foreground : "white")
                                    : (root.bar ? root.bar.foreground : "white")
                            opacity: root.mode === "off" ? 0.45 : (index === 1 ? 1.0 : 0.72)
                        }
                    }
                }
            }

            Text {
                visible: root.showCounts && root.managedActiveCount > 0
                text: String(root.managedActiveCount)
                color: root.frozenCount > 0 ? "#bb9af7" : "#e0af68"
                font.family: root.bar ? root.bar.fontFamily : ""
                font.pixelSize: 11
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    PopupCard {
        id: popout
        anchorItem: button
        bar: root.bar
        open: root.popoutOpen
        contentWidth: popout.fittedContentWidth(400, 440)
        contentHeight: popout.fittedContentHeight(panelColumn.implicitHeight, 560)
        onOpenChanged: if (!open && root.popoutOpen) root.popoutOpen = false

        ColumnLayout {
            id: panelColumn
            width: popout.contentWidth - popout.padding * 2
            spacing: 10

            // Header: Title + monitor count + Mode switcher
            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Text {
                        text: "Stagehand"
                        color: root.bar ? root.bar.foreground : "white"
                        font.family: root.bar ? root.bar.fontFamily : ""
                        font.pixelSize: 14
                        font.bold: true
                    }
                    Text {
                        readonly property int monCount: root.service ? root.service.monitors.length : 0
                        readonly property var t: root.service ? root.service.timers : ({ lowUtilMinutes: 10, freezeMinutes: 15 })
                        text: (monCount > 0 ? monCount + (monCount === 1 ? " screen" : " screens") : "Waiting for Hyprland")
                            + (root.mode !== "off" ? " · " + (t.lowUtilMinutes !== null ? t.lowUtilMinutes + "m low" : "no low") + " / " + (t.freezeMinutes !== null ? t.freezeMinutes + "m freeze" : "no freeze") : " · paused")
                        color: root.bar ? root.bar.foreground : "#a9b1d6"
                        opacity: 0.7
                        font.family: root.bar ? root.bar.fontFamily : ""
                        font.pixelSize: 11
                    }
                }

                // Segmented mode buttons
                Row {
                    spacing: 4
                    Repeater {
                        model: [
                            { id: "auto", label: "Auto" },
                            { id: "gaming", label: "Gaming" },
                            { id: "off", label: "Off" }
                        ]
                        Rectangle {
                            id: modeBtn
                            required property var modelData
                            readonly property bool active: root.mode === modelData.id
                            height: 24
                            width: modeText.implicitWidth + 14
                            radius: 6
                            color: modeBtn.active
                                ? (modelData.id === "gaming" ? "#e0af68" : "#7aa2f7")
                                : Qt.rgba(1, 1, 1, 0.08)

                            Text {
                                id: modeText
                                anchors.centerIn: parent
                                text: modeBtn.modelData.label
                                font.family: root.bar ? root.bar.fontFamily : ""
                                font.pixelSize: 11
                                font.bold: modeBtn.active
                                color: modeBtn.active ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                            }

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: if (root.service) root.service.setMode(modeBtn.modelData.id)
                            }
                        }
                    }
                }
            }

            // Media / Calls auto-exempt toggle row
            Rectangle {
                Layout.fillWidth: true
                height: 32
                radius: 6
                color: Qt.rgba(1, 1, 1, 0.05)

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 10
                    anchors.rightMargin: 10

                    Text {
                        Layout.fillWidth: true
                        text: "Auto-exempt active media & calls (MPRIS + PipeWire)"
                        color: root.bar ? root.bar.foreground : "white"
                        opacity: 0.9
                        font.family: root.bar ? root.bar.fontFamily : ""
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }

                    Rectangle {
                        id: mediaToggle
                        readonly property bool on: root.service ? root.service.mediaExempt : true
                        width: 40
                        height: 20
                        radius: 10
                        color: mediaToggle.on ? "#9ece6a" : Qt.rgba(1, 1, 1, 0.16)

                        Text {
                            anchors.centerIn: parent
                            text: mediaToggle.on ? "ON" : "OFF"
                            font.pixelSize: 9
                            font.bold: true
                            color: mediaToggle.on ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: if (root.service) root.service.setMediaExempt(!mediaToggle.on)
                        }
                    }
                }
            }

            // Section 1: Running GUI Apps & AppImages
            Text {
                text: "RUNNING APPS (" + (root.service ? root.service.apps.length : 0) + ")"
                color: root.bar ? root.bar.foreground : "#a9b1d6"
                opacity: 0.6
                font.family: root.bar ? root.bar.fontFamily : ""
                font.pixelSize: 10
                font.bold: true
            }

            Flickable {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(200, Math.max(36, appsCol.implicitHeight))
                contentHeight: appsCol.implicitHeight
                clip: true

                ColumnLayout {
                    id: appsCol
                    width: parent.width
                    spacing: 4

                    Text {
                        visible: !root.service || root.service.apps.length === 0
                        text: "No GUI windows detected yet."
                        color: root.bar ? root.bar.foreground : "#a9b1d6"
                        opacity: 0.55
                        font.pixelSize: 11
                    }

                    Repeater {
                        model: root.service ? root.service.apps : []
                        Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: 32
                            radius: 6
                            color: Qt.rgba(1, 1, 1, 0.04)

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.name + (modelData.kind === "appimage" ? " [AppImage]" : "")
                                    color: root.bar ? root.bar.foreground : "white"
                                    font.family: root.bar ? root.bar.fontFamily : ""
                                    font.pixelSize: 12
                                    elide: Text.ElideRight
                                }

                                Text {
                                    text: root.stageLabel(modelData)
                                    color: root.stageTint(modelData)
                                    font.family: root.bar ? root.bar.fontFamily : ""
                                    font.pixelSize: 10
                                    font.bold: true
                                }

                                // Session-only Exempt toggle (disabled for default terminals)
                                Rectangle {
                                    id: appExemptBtn
                                    visible: modelData.exemptReason !== "terminal"
                                    readonly property bool active: !!modelData.sessionExempt || !!modelData.pinned
                                    width: 52
                                    height: 20
                                    radius: 5
                                    color: appExemptBtn.active ? "#7aa2f7" : Qt.rgba(1, 1, 1, 0.10)

                                    Text {
                                        anchors.centerIn: parent
                                        text: appExemptBtn.active ? "Exempt" : "Manage"
                                        font.pixelSize: 10
                                        font.bold: appExemptBtn.active
                                        color: appExemptBtn.active ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: if (root.service) root.service.toggleExempt("app", modelData.key)
                                    }
                                }

                                // Permanent Pin toggle (saves to stagehand.toml)
                                Rectangle {
                                    id: appPinBtn
                                    visible: modelData.exemptReason !== "terminal"
                                    readonly property bool pinned: !!modelData.pinned
                                    width: 24
                                    height: 20
                                    radius: 5
                                    color: appPinBtn.pinned ? "#bb9af7" : Qt.rgba(1, 1, 1, 0.08)

                                    Text {
                                        anchors.centerIn: parent
                                        text: appPinBtn.pinned ? "★" : "☆"
                                        font.pixelSize: 11
                                        color: appPinBtn.pinned ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: if (root.service) root.service.togglePin("app", modelData.key)
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Section 2: Chromium Per-URL Web Apps / Tabs
            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: "CHROMIUM WEB APPS / URLS (" + (root.service ? root.service.urls.length : 0) + ")"
                    color: root.bar ? root.bar.foreground : "#a9b1d6"
                    opacity: 0.6
                    font.family: root.bar ? root.bar.fontFamily : ""
                    font.pixelSize: 10
                    font.bold: true
                }
                Text {
                    text: root.service && root.service.chromiumConnected ? "Companion linked" : "Companion offline"
                    color: root.service && root.service.chromiumConnected ? "#9ece6a" : "#e0af68"
                    font.pixelSize: 10
                }
            }

            Flickable {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(160, Math.max(30, urlsCol.implicitHeight))
                contentHeight: urlsCol.implicitHeight
                clip: true

                ColumnLayout {
                    id: urlsCol
                    width: parent.width
                    spacing: 4

                    Text {
                        visible: !root.service || root.service.urls.length === 0
                        text: root.service && root.service.chromiumConnected
                            ? "No HTTP/HTTPS tabs open."
                            : "Load chromium-companion/ in chrome://extensions for per-URL control."
                        color: root.bar ? root.bar.foreground : "#a9b1d6"
                        opacity: 0.55
                        font.pixelSize: 11
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }

                    Repeater {
                        model: root.service ? root.service.urls : []
                        Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: 30
                            radius: 6
                            color: Qt.rgba(1, 1, 1, 0.04)

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8
                                spacing: 6

                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.domain + (modelData.tabCount > 1 ? " (" + modelData.tabCount + ")" : "")
                                    color: root.bar ? root.bar.foreground : "white"
                                    font.family: root.bar ? root.bar.fontFamily : ""
                                    font.pixelSize: 11
                                    elide: Text.ElideRight
                                }

                                Text {
                                    text: root.stageLabel(modelData)
                                    color: root.stageTint(modelData)
                                    font.family: root.bar ? root.bar.fontFamily : ""
                                    font.pixelSize: 10
                                    font.bold: true
                                }

                                Rectangle {
                                    id: urlExemptBtn
                                    readonly property bool active: !!modelData.sessionExempt || !!modelData.pinned
                                    width: 52
                                    height: 20
                                    radius: 5
                                    color: urlExemptBtn.active ? "#7aa2f7" : Qt.rgba(1, 1, 1, 0.10)

                                    Text {
                                        anchors.centerIn: parent
                                        text: urlExemptBtn.active ? "Exempt" : "Manage"
                                        font.pixelSize: 10
                                        font.bold: urlExemptBtn.active
                                        color: urlExemptBtn.active ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: if (root.service) root.service.toggleExempt("url", modelData.domain)
                                    }
                                }

                                Rectangle {
                                    id: urlPinBtn
                                    readonly property bool pinned: !!modelData.pinned
                                    width: 24
                                    height: 20
                                    radius: 5
                                    color: urlPinBtn.pinned ? "#bb9af7" : Qt.rgba(1, 1, 1, 0.08)

                                    Text {
                                        anchors.centerIn: parent
                                        text: urlPinBtn.pinned ? "★" : "☆"
                                        font.pixelSize: 11
                                        color: urlPinBtn.pinned ? "#1a1b26" : (root.bar ? root.bar.foreground : "white")
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: if (root.service) root.service.togglePin("url", modelData.domain)
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // Footer: Error message + Config / Reload buttons
            Text {
                visible: !!(root.service && root.service.error)
                text: root.service ? root.service.error : ""
                color: "#f7768e"
                font.pixelSize: 10
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Text {
                    Layout.fillWidth: true
                    text: "Exempt = session only · ★ = pinned to TOML"
                    color: root.bar ? root.bar.foreground : "#a9b1d6"
                    opacity: 0.55
                    font.pixelSize: 10
                }

                Rectangle {
                    height: 24
                    width: reloadTxt.implicitWidth + 14
                    radius: 6
                    color: Qt.rgba(1, 1, 1, 0.08)
                    Text {
                        id: reloadTxt
                        anchors.centerIn: parent
                        text: "Reload"
                        font.pixelSize: 11
                        color: root.bar ? root.bar.foreground : "white"
                    }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: if (root.service) root.service.reloadConfig()
                    }
                }

                Rectangle {
                    height: 24
                    width: editTxt.implicitWidth + 14
                    radius: 6
                    color: Qt.rgba(1, 1, 1, 0.12)
                    Text {
                        id: editTxt
                        anchors.centerIn: parent
                        text: "Edit TOML"
                        font.pixelSize: 11
                        color: root.bar ? root.bar.foreground : "white"
                    }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            root.popoutOpen = false;
                            if (root.service) root.service.editConfig();
                        }
                    }
                }
            }
        }
    }
}
