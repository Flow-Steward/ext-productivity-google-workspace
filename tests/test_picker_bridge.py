"""Browser bridge behaviour, run in Node against stubbed Google libraries."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs the local Node interpreter on a bundled asset
from pathlib import Path

import pytest

BUNDLE_ROOT = Path(__file__).resolve().parents[1]
BRIDGE = BUNDLE_ROOT / "assets/google-picker-bridge.js"
NODE = shutil.which("node")

# The harness evaluates the bridge with fake timers, a fake gapi Picker loader
# and a fake GIS token client. SCENARIO decides what the token client does.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const scenario = process.argv[2];
const timers = [];
const sandbox = {
  location: { origin: "https://flow-steward.example.test" },
  setTimeout(callback, delay) { timers.push({ callback, delay, cleared: false }); return timers.length; },
  clearTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
};
sandbox.globalThis = sandbox;
let tokenClient = null;
let built = null;
sandbox.gapi = { load(name, callback) { callback(); } };
sandbox.google = {
  picker: {
    ViewId: { DOCS: "docs", SPREADSHEETS: "sheets" },
    Response: { ACTION: "action", DOCUMENTS: "docs" },
    Action: { PICKED: "picked", CANCEL: "cancel" },
    Document: { ID: "id", NAME: "name", MIME_TYPE: "mime", PARENTS: "parents" },
    DocsView: class { setIncludeFolders() {} setSelectFolderEnabled() {} },
    PickerBuilder: class {
      addView() { return this; } setAppId() { return this; } setDeveloperKey() { return this; }
      setOAuthToken(token) { this.token = token; return this; } setOrigin() { return this; }
      setCallback(callback) { this.callback = callback; return this; }
      build() { built = this; return { setVisible() {} }; }
    },
  },
  accounts: { oauth2: { initTokenClient(config) {
    tokenClient = config;
    return { requestAccessToken() {
      if (scenario === "throws") throw new Error("boom");
    } };
  } } },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const SCOPE = "https://www.googleapis.com/auth/drive.file";
const outcome = sandbox.FlowStewardGoogleWorkspacePicker.open({
  bootstrap: {
    client_id: "picker-client.apps.googleusercontent.com",
    developer_key: "AIza-picker-browser-key",
    app_id: "123456789",
    origin: "https://flow-steward.example.test",
    email_hint: "person@example.test",
    scope: SCOPE,
  },
  options: { resource_kind: "spreadsheet" },
}).then((value) => ({ resolved: value }), (error) => ({ rejected: error.message }));
const fire = (delay) => timers
  .filter((timer) => timer.delay === delay && !timer.cleared)
  .forEach((timer) => timer.callback());
(async () => {
  await Promise.resolve();
  if (scenario === "timeout") {
    fire(120000);
  } else if (scenario === "late_callback_after_timeout") {
    fire(120000);
    tokenClient.callback({ access_token: "token", scope: SCOPE });
  } else if (scenario === "popup_closed" || scenario === "popup_failed_to_open" || scenario === "unknown") {
    tokenClient.error_callback({ type: scenario });
  } else if (scenario === "error_without_type") {
    tokenClient.error_callback(undefined);
  } else if (scenario === "granted_then_timer") {
    tokenClient.callback({ access_token: "token", scope: SCOPE });
    tokenClient.error_callback({ type: "popup_closed" });
    fire(120000);
    await new Promise((resolve) => setImmediate(resolve));
    built.callback({ action: "picked", docs: [
      { id: "sheet-1", name: "Budget", mime: "application/vnd.google-apps.spreadsheet", parents: [] },
    ] });
  }
  const result = await outcome;
  const pending = timers.filter((timer) => timer.delay === 120000 && !timer.cleared).length;
  process.stdout.write(JSON.stringify({ ...result, pending_authorization_timers: pending }));
})();
"""

pytestmark = pytest.mark.skipif(NODE is None, reason="node is required for bridge tests")


def _run(scenario: str) -> dict:
    completed = subprocess.run(  # nosec B603 - fixed argv, local interpreter
        [NODE or "node", "-e", HARNESS, "--", str(BRIDGE), scenario],
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    return json.loads(completed.stdout)


def test_bridge_declares_bounded_authorization_wait() -> None:
    source = BRIDGE.read_text()

    assert "const AUTHORIZATION_TIMEOUT_MS = 120000;" in source


def test_unanswered_authorization_rejects_after_the_bounded_wait() -> None:
    assert _run("timeout") == {
        "rejected": "google_picker_authorization_timeout",
        "pending_authorization_timers": 0,
    }


def test_late_token_after_timeout_is_ignored() -> None:
    assert _run("late_callback_after_timeout") == {
        "rejected": "google_picker_authorization_timeout",
        "pending_authorization_timers": 0,
    }


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        ("popup_closed", "google_picker_authorization_cancelled"),
        ("popup_failed_to_open", "google_picker_popup_blocked"),
        ("unknown", "google_picker_authorization_failed"),
        ("error_without_type", "google_picker_authorization_failed"),
        ("throws", "google_picker_authorization_failed"),
    ],
)
def test_reported_authorization_errors_reject_promptly(scenario: str, code: str) -> None:
    assert _run(scenario) == {"rejected": code, "pending_authorization_timers": 0}


def test_granted_token_settles_once_and_clears_the_wait() -> None:
    assert _run("granted_then_timer") == {
        "resolved": [
            {
                "id": "sheet-1",
                "name": "Budget",
                "mime_type": "application/vnd.google-apps.spreadsheet",
                "parent_ids": [],
            }
        ],
        "pending_authorization_timers": 0,
    }
