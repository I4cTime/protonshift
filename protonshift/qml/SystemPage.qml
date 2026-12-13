import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import App

// System dashboard: GPU, power profile, session/host info (`system`
// controller), and whether this PC is ready to run games (`healthCtl`, the
// HealthController handed in by main.qml).
ColumnLayout {
    id: page
    spacing: Theme.spaceLg

    property var healthCtl: null
    readonly property var pcChecks: page.healthCtl ? page.healthCtl.pcChecks : []
    readonly property bool pcChecked: page.healthCtl !== null && page.healthCtl.pcChecked


    function tempColor(t) {
        if (t < 0) return Theme.muted
        if (t < 55) return Theme.success
        if (t < 78) return Theme.warning
        return Theme.danger
    }

    // Keyboard focus moving onto a control below or above the visible part of
    // the scroll area brings that control into view.
    function revealInScroller(item) {
        const flick = scroller.contentItem as Flickable
        const top = item.mapToItem(content, 0, 0).y
        const bottom = top + item.height
        if (top < flick.contentY)
            flick.contentY = top
        else if (bottom > flick.contentY + flick.height)
            flick.contentY = Math.min(bottom - flick.height, flick.contentHeight - flick.height)
    }

    RowLayout {
        Layout.fillWidth: true
        PsSectionHeader {
            Layout.fillWidth: true
            text: "System"
            subtitle: "Hardware, drivers, and session"
        }
        BusyIndicator {
            running: system.loading; visible: system.loading
            implicitWidth: 22; implicitHeight: 22
        }
        PsButton {
            text: "Refresh"; primary: false
            onClicked: {
                system.refresh()
                if (page.healthCtl) page.healthCtl.refreshPc()
            }
        }
    }

    // Everything below the header scrolls when the window is too short for it;
    // each card takes the height of its content, so a tall window leaves the
    // space under the last card empty instead of stretching a card into it.
    ScrollView {
        id: scroller
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentWidth: availableWidth
        clip: true

        ColumnLayout {
            id: content
            width: parent.width
            spacing: Theme.spaceLg

            // --- GPU + power row ---------------------------------------------------
            // As tall as the taller card's content; both cards fill that height
            // so the row stays even.
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(gpuCol.implicitHeight,
                                                 powerCard.visible ? powerCol.implicitHeight : 0)
                                        + 2 * Theme.spaceLg
                spacing: Theme.spaceLg

                // GPU(s)
                PsCard {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    glowing: true
                    ColumnLayout {
                        id: gpuCol
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.margins: Theme.spaceLg
                        spacing: Theme.space

                        PsSectionHeader { Layout.fillWidth: true; text: "Graphics" }

                        Text {
                            visible: system.gpus.length === 0 && !system.loading
                            text: "No GPU detected."
                            color: Theme.faint
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsSmall
                        }

                        Repeater {
                            model: system.gpus
                            delegate: ColumnLayout {
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true
                                spacing: Theme.spaceXs

                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.name
                                    wrapMode: Text.WordWrap
                                    color: Theme.text
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsTitle
                                    font.weight: Font.Bold
                                }
                                RowLayout {
                                    spacing: Theme.spaceSm
                                    Repeater {
                                        model: [
                                            { l: "Driver", v: modelData.driver || "-" },
                                            { l: "VRAM", v: modelData.vramMb >= 0 ? (modelData.vramMb + " MB") : "-" }
                                        ]
                                        delegate: Rectangle {
                                            id: chipItem
                                            required property var modelData
                                            implicitWidth: chipRow.implicitWidth + 20
                                            implicitHeight: 26
                                            radius: 13
                                            color: Theme.bgDeep
                                            border.color: Theme.border
                                            border.width: 1
                                            RowLayout {
                                                id: chipRow
                                                anchors.centerIn: parent
                                                spacing: 5
                                                Text {
                                                    text: chipItem.modelData.l
                                                    color: Theme.faint
                                                    font.family: Theme.fontFamily
                                                    font.pixelSize: Theme.fsCaption
                                                }
                                                Text {
                                                    text: chipItem.modelData.v
                                                    color: Theme.text
                                                    font.family: Theme.monoFamily
                                                    font.pixelSize: Theme.fsCaption
                                                    font.weight: Font.DemiBold
                                                }
                                            }
                                        }
                                    }
                                    Item { Layout.fillWidth: true }
                                    // temperature
                                    RowLayout {
                                        spacing: 6
                                        visible: modelData.temperature >= 0
                                        Rectangle {
                                            width: 10; height: 10; radius: 5
                                            color: page.tempColor(modelData.temperature)
                                        }
                                        Text {
                                            text: Math.round(modelData.temperature) + "°C"
                                            color: page.tempColor(modelData.temperature)
                                            font.family: Theme.monoFamily
                                            font.pixelSize: Theme.fsBody
                                            font.weight: Font.Bold
                                        }
                                    }
                                }
                                Rectangle {
                                    Layout.fillWidth: true; height: 1; color: Theme.border
                                    visible: index < system.gpus.length - 1
                                }
                            }
                        }
                    }
                }

                // Power profile
                PsCard {
                    id: powerCard
                    Layout.preferredWidth: 300
                    Layout.fillHeight: true
                    visible: system.powerProfiles.length > 0
                    ColumnLayout {
                        id: powerCol
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.margins: Theme.spaceLg
                        spacing: Theme.space
                        PsSectionHeader { Layout.fillWidth: true; text: "Power profile" }

                        // Every profile is always shown in full; the page scrolls, not the list.
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: Theme.spaceXs
                            Repeater {
                                model: system.powerProfiles
                                delegate: Rectangle {
                                    id: profileRow
                                    required property string modelData
                                    Layout.fillWidth: true
                                    implicitHeight: 44
                                    radius: Theme.radiusSm
                                    property bool active: system.currentProfile === modelData
                                    color: active ? Theme.surfaceElevated : (pw.hovered ? Theme.surface : Theme.bgDeep)
                                    border.color: activeFocus ? Theme.accentBright : (active ? Theme.primary : Theme.border)
                                    border.width: (active || activeFocus) ? 2 : 1
                                    Behavior on color { ColorAnimation { duration: 120 } }
                                    HoverHandler { id: pw }
                                    TapHandler { onTapped: profileRow.choose() }
                                    function choose() {
                                        if (profileRow.active) return
                                        sounds.play("toggle_on")
                                        system.setPowerProfile(profileRow.modelData)
                                    }
                                    activeFocusOnTab: true
                                    onActiveFocusChanged: if (activeFocus) page.revealInScroller(profileRow)
                                    Keys.onSpacePressed: profileRow.choose()
                                    Keys.onReturnPressed: profileRow.choose()
                                    Keys.onEnterPressed: profileRow.choose()
                                    Accessible.onPressAction: profileRow.choose()
                                    Accessible.role: Accessible.Button
                                    Accessible.name: profileRow.modelData.charAt(0).toUpperCase() + profileRow.modelData.slice(1) + (profileRow.active ? " (active)" : "")
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: Theme.space
                                        anchors.rightMargin: Theme.space
                                        Text {
                                            Layout.fillWidth: true
                                            text: profileRow.modelData.charAt(0).toUpperCase() + profileRow.modelData.slice(1)
                                            color: profileRow.active ? Theme.text : Theme.muted
                                            font.family: Theme.fontFamily
                                            font.pixelSize: Theme.fsSmall
                                            font.weight: profileRow.active ? Font.Bold : Font.Normal
                                        }
                                        Rectangle {
                                            visible: profileRow.active
                                            width: 8; height: 8; radius: 4; color: Theme.primary
                                        }
                                    }
                                }
                            }
                        }
                        Text {
                            Layout.fillWidth: true
                            visible: system.status.length > 0
                            text: system.status
                            wrapMode: Text.WordWrap
                            color: system.statusOk ? Theme.success : Theme.danger
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                        }
                    }
                }
            }

            // --- system info -------------------------------------------------------
            PsCard {
                Layout.fillWidth: true
                Layout.preferredHeight: infoCol.implicitHeight + 2 * Theme.spaceLg
                ColumnLayout {
                    id: infoCol
                    anchors.fill: parent
                    anchors.margins: Theme.spaceLg
                    spacing: Theme.space
                    PsSectionHeader { Layout.fillWidth: true; text: "Session" }
                    GridLayout {
                        id: infoGrid
                        Layout.fillWidth: true
                        columns: 3
                        columnSpacing: Theme.spaceXl
                        rowSpacing: Theme.space
                        Repeater {
                            model: [
                                { l: "Distro", v: system.systemInfo.distro || "-" },
                                { l: "Kernel", v: system.systemInfo.kernel || "-" },
                                { l: "CPU", v: system.systemInfo.cpu || "-" },
                                { l: "Session", v: system.systemInfo.sessionType || "-" },
                                { l: "Desktop", v: system.systemInfo.desktop || "-" },
                                { l: "Arch", v: system.systemInfo.arch || "-" }
                            ]
                            delegate: ColumnLayout {
                                required property var modelData
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    text: modelData.l
                                    color: Theme.muted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    Layout.fillWidth: true
                                    text: modelData.v
                                    wrapMode: Text.WrapAnywhere
                                    color: Theme.text
                                    font.family: Theme.monoFamily
                                    font.pixelSize: Theme.fsSmall
                                }
                            }
                        }
                    }
                }
            }

            // --- game readiness: the checks every game on this PC depends on ----------
            PsCard {
                Layout.fillWidth: true
                Layout.preferredHeight: readyCol.implicitHeight + 2 * Theme.spaceLg
                ColumnLayout {
                    id: readyCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: Theme.spaceLg
                    spacing: Theme.space
                    PsSectionHeader {
                        Layout.fillWidth: true
                        text: "Game readiness"
                        subtitle: "What every game on this PC needs"
                    }
                    Text {
                        visible: !page.pcChecked || page.pcChecks.length === 0
                        text: page.pcChecked ? "Could not check this PC." : "Checking…"
                        color: Theme.faint
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsSmall
                    }
                    Repeater {
                        model: page.pcChecks
                        delegate: RowLayout {
                            id: checkRow
                            required property var modelData
                            readonly property string checkState: checkRow.modelData.state
                            readonly property color tone: checkRow.checkState === "ok" ? Theme.success
                                                          : (checkRow.checkState === "problem" ? Theme.danger : Theme.muted)
                            Layout.fillWidth: true
                            spacing: Theme.spaceSm
                            Accessible.role: Accessible.StaticText
                            Accessible.name: (checkRow.checkState === "ok" ? "Fine" : (checkRow.checkState === "problem" ? "Problem" : "Could not check"))
                                             + ": " + checkRow.modelData.title
                            Accessible.description: checkRow.modelData.detail
                            // state mark: glyph and tone (the accessible name says it in words)
                            Rectangle {
                                Layout.alignment: Qt.AlignTop
                                implicitWidth: 20
                                implicitHeight: 20
                                radius: 10
                                color: "transparent"
                                border.width: 1
                                border.color: checkRow.tone
                                Text {
                                    anchors.centerIn: parent
                                    text: checkRow.checkState === "ok" ? "\u2713" : (checkRow.checkState === "problem" ? "\u2715" : "?")
                                    color: checkRow.tone
                                    font.family: Theme.fontFamily
                                    font.pixelSize: 11
                                    font.bold: true
                                }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Text {
                                    Layout.fillWidth: true
                                    text: checkRow.modelData.title
                                    wrapMode: Text.WordWrap
                                    color: Theme.text
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsSmall
                                    font.weight: Font.DemiBold
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: checkRow.modelData.detail.length > 0
                                    text: checkRow.modelData.detail
                                    wrapMode: Text.WordWrap
                                    color: Theme.muted
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                                Text {
                                    Layout.fillWidth: true
                                    visible: checkRow.modelData.fix.length > 0
                                    text: "What to do: " + checkRow.modelData.fix
                                    wrapMode: Text.WordWrap
                                    color: Theme.text
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fsCaption
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
