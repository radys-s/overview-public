import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

// The count of what needs you on the Overview dashboard, read once a minute from the
// local web service. Hidden while the service does not answer.
BarWidget {
  id: root
  moduleName: "overview.indicator"

  property bool up: false
  property int count: 0
  property bool pressing: false
  property string summary: ""

  function refresh() {
    if (!read.running) read.running = true
  }

  function take(text) {
    try {
      var answer = JSON.parse(text)
      count = answer.count
      pressing = answer.pressing
      summary = answer.lines.join("\n")
      up = true
    } catch (e) {
      up = false
    }
  }

  function open() {
    if (root.bar) root.bar.run(root.setting("command", "xdg-open http://127.0.0.1:8765/"))
  }

  visible: up
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  ShellIpc {
    target: "overview.indicator"

    function refresh(): void {
      root.broadcast("refresh")
    }
  }

  Process {
    id: read
    command: ["curl", "-sf", "--max-time", "3", root.setting("url", "http://127.0.0.1:8765/api/bar")]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.take(text)
    }
    onExited: function(exitCode) {
      if (exitCode !== 0) root.up = false
    }
  }

  Timer {
    interval: 60000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    labelText: root.count > 0 ? String(root.count) : ""
    active: root.pressing
    fixedWidth: -1
    tooltipText: root.summary !== "" ? root.summary : "Overview: nothing needs you"
    onPressed: root.open()
  }
}
