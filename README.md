<p align="center"><sub>English · <a href="doc/zh-CN/README.md">简体中文</a></sub></p>

<p align="center">
  <img src="server/web/inkfinch.svg" width="96" height="96" alt="InkFinch">
</p>

<h1 align="center">InkFinch</h1>

<p align="center">
  <strong>InkFinch (墨雀) turns a spare Android phone or e-ink device into a status board for AI coding sessions on your Mac.</strong>
</p>

<p align="center">
  See which turn is running, which one finished, and which one is waiting for you — at a glance, with the device sitting next to your keyboard.<br>
  Built for e-ink: high-contrast black and white, no animations, and no redraws when nothing changes. Page turns scroll the reply only.<br>
  Tap a phone notification to read the reply; click a Mac notification to jump straight back to the VS Code terminal, Codex conversation, or DSH session that sent it.
</p>

<p align="center">
  <a href="https://github.com/maliaosaide/InkFinch/releases/latest"><img src="https://img.shields.io/github/v/release/maliaosaide/InkFinch?style=flat-square" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/platform-macOS%2013%2B%20%7C%20Android%2010%2B-blue?style=flat-square" alt="macOS 13+ / Android 10+">
  <img src="https://img.shields.io/badge/display-e--ink%20optimized-black?style=flat-square" alt="E-ink optimized">
  <img src="https://img.shields.io/badge/network-LAN%20only-success?style=flat-square" alt="LAN only">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-blue?style=flat-square" alt="AGPL-3.0"></a>
</p>

<p align="center">
  <a href="https://github.com/maliaosaide/InkFinch/releases/latest"><strong>Download</strong></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#e-ink-optimization">E-ink</a> ·
  <a href="#supported-tools">Supported tools</a> ·
  <a href="#plugins">Plugins</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="macos/README.md">Mac app</a>
</p>

![InkFinch board: sessions sorted into waiting, running, and idle on the left; the selected task's phase, elapsed time, and tool-call progress on the right](doc/board-example-en.png)

<p align="center"><sub>Sample data with English labels. High-contrast black and white, no animation, no redraw when unchanged. The phone and Mac connect directly over the LAN — no cloud relay and no Google Mobile Services. The shipping app UI is currently in Chinese.</sub></p>

## What problem does it solve?

When you run several AI coding sessions at once, the real attention cost isn't writing code — it's repeatedly checking which one needs you: one is running, another is waiting for permission, a third has already finished. Switching windows, scrolling terminals, and chasing notifications fragments your focus.

InkFinch moves that status onto a spare Android phone or e-ink device. Put it next to your keyboard: the left column sorts sessions into **Waiting for you → Running → Idle**, and the right column shows the current phase, elapsed time, tool calls, and the Markdown reply. No window switching, no staring at Notification Center. Click a Mac notification to jump back to the session that sent it.

E-ink is always-on, low-power, and easy on the eyes, which makes it a good desk-side status board. But e-ink refreshes slowly and ghosts easily, so a normal web page looks flashy and smeared on it. InkFinch doesn't reuse a generic page: it uses a dedicated black-and-white, animation-free layout that avoids unnecessary redraws.

Good fit if you:

- run multiple Claude Code, Codex, DSH, pi, or OMP sessions;
- have a spare Android phone or an e-ink device;
- want an always-on status board without another glowing screen;
- want code and replies to stay on your local network.

## How it works

InkFinch has two parts: a Mac background service reads local AI tool session records and serves the board; an Android device (phone or e-ink) displays it and raises notifications. They connect directly over the LAN, with no cloud in between.

![How InkFinch works: an Android device connects to the Mac background service over the LAN; the service reads local session records from Claude Code, Codex, DSH, pi, and agy](doc/how-it-works-en.svg)

<p align="center"><sub>Read-only collection · direct LAN connection · no cloud relay</sub></p>

## E-ink optimization

Layout, refresh behavior, and page turning are all designed around e-ink. Regular Android phones work too; e-ink just makes these trade-offs more valuable.

- **No flashing**: when data hasn't changed, only the elapsed time updates; the list is not redrawn. Page turns scroll the right pane only and never switch sessions.
- **High contrast**: pure black and white, no animation, no background fills. Markdown uses size, weight, and whitespace instead of color. Tables become row-by-row cards on narrow screens instead of being squeezed into three columns.
- **Always on, easy on the eyes**: the board stays awake while in the foreground, but elapsed time updates on the 5-second poll instead of running a per-second animation.
- **Physical page turns**: volume +/− turns pages, including Bluetooth knobs that send volume keys; system volume control returns when you leave the board.
- **Reading position preserved**: when the list reorders, the selected session stays selected; a reply you're halfway through won't be yanked back to the top.
- **Low power**: e-ink doesn't emit light; background polling defaults to 20 seconds and can be set to 5–120 seconds to balance timeliness and battery.

## Core features

### See who is waiting for you

![Board example: the waiting session is at the top; the right pane shows the current phase and the pending choice](doc/board-attention-en.png)

<p align="center"><sub>Waiting for you · sample data</sub></p>

When an agent explicitly asks for a choice, confirmation, or input, the session jumps to the top and the phone raises a separate alert. The same request won't re-alert on every poll and is cleared after you answer; **the choice is still made in the original session** — InkFinch never clicks Confirm for you.

### Real progress, not guesses

![Progress example: the right pane shows the current phase, start time, elapsed time, tool-call count, and running subtasks](doc/board-progress-en.png)

<p align="center"><sub>Running · sample data</sub></p>

The right pane shows the current phase, start time, elapsed time, and the tool-call count and subtasks that can be confirmed from tool records. When there isn't enough information, it shows only what is known and never presents the previous turn's reply as new progress. The board refreshes every 5 seconds; if the list reorders, it follows the selected session and won't yank a reply you're reading back to the top.

### Replies on the phone

![Reader example: the right pane renders Markdown headings, code blocks, and tables; the body scrolls](doc/board-reader-en.png)

<p align="center"><sub>Markdown reader · sample data</sub></p>

Markdown, code blocks, lists, and tables are rendered; the body scrolls. If a new turn hasn't produced a reply yet, the old body is labeled "Previous reply"; when a structured reply exists, the raw terminal view is collapsed by default and can be expanded.

### Notification jump

- **Mac notification**: click to return to the VS Code terminal, Codex conversation, DSH session, or system terminal tab that sent the alert.
- **Phone notification**: tap to open the matching board session; it never sends a message or approves an action.

Matching uses session identity and process information, not titles or window order; if there isn't exactly one target, it won't guess. Completion, failure, and waiting alerts are independent and deduplicated by session and turn.

### Local only

The phone and Mac connect directly; no cloud relay, Google Mobile Services, or always-on USB. Reading the board does not modify sessions. [Host integration management](macos/README.md#宿主接入与更新保护) runs on the Mac only; installing or repairing a host integration requires an explicit local action. Replies use the host’s API, not simulated keystrokes.

## Supported tools

| Tool | Board and alerts | Mac notification click |
| --- | --- | --- |
| **Claude Code CLI** | Current session, replies, tool calls, and subtasks; recognizes choices and permission prompts | Configure the [Claude Hook](macos/README.md#claude-code-cli本地-vs-code) and [VS Code extension](tools/vscode/README.md) to focus the local integrated terminal |
| **Codex desktop** | Local user sessions currently running or waiting (`status.type = active`), plus sessions with a real turn in the last 30 minutes; loaded-but-idle threads, archived threads, and subtasks are excluded | Opens the original conversation via `codex://`; no plugin needed |
| **DeepSeek Harness (DSH)** | Sessions with actual turn activity in the last 10 minutes; recognizes questions and approvals. Opening, resuming, or renaming alone doesn't restart the timer | Install the [DSH plugin](tools/dsh/README.md); locates by session ID, not title |
| **pi CLI** | The [pi extension](tools/README.md#pi-cli) reports turn state, tool progress, replies, and waiting-for-input alerts | pi extension + VS Code extension return to the original terminal |
| **OMP (Oh My Pi)** | The [OMP extension](tools/omp/README.md) reports interactive main-session turns, tool progress, final replies, approvals, built-in `ask` forms, and plan reviews; background waits and retries don't trigger early completion | OMP extension + VS Code extension, or the system Terminal matched by TTY, return to the original terminal |
| **Antigravity CLI (`agy`)** | Read-only view of the local session bound to the current terminal; shows progress, the final reply, and confirmed failures | VS Code extension, or the system Terminal matched by TTY; may require Automation permission the first time. No AGY plugin needed |
| **Codex CLI, pi without the extension** | Only the process and readable tmux pane; "running" doesn't mean a reply is being generated | No reliable completion alert or focus |

InkFinch observes `agy` read-only; it never launches it, sends messages, or changes its configuration. Antigravity desktop is not supported. Different tools signal waiting differently; a plain question, idle state, or waiting on a background task doesn't automatically count as "needs your choice." See [progress and phone alerts](macos/README.md#运行进度和手机待处理提醒) for details.

## Plugins

InkFinch ships purpose-built plugins and hooks for several tools to cover state detection and precise focus that generic notifications can't. **Install only what you need.**

| Plugin / integration | What it does | When you need it |
| --- | --- | --- |
| **VS Code extension** `inkfinch.terminal-focus` | Focuses the matching VS Code integrated terminal from a Mac notification; doesn't guess by window order | Claude Code CLI, pi, or agy, if you want notifications to return to the original terminal |
| **Claude Code Hook** | Sends turn-completed, failure, and notification events to the Mac app | Claude Code CLI, for desktop alerts and more accurate terminal focus |
| **pi extension** `inkfinch.ts` | Reports turn state, tool progress, replies, and waiting-for-input alerts | pi CLI, if you want real state and Markdown replies on the board |
| **OMP extension** `omp/inkfinch.ts` | Reports interactive OMP turn state, tools, replies, approvals/forms/plan-review waits, completion alerts, and guarded voice replies | OMP CLI 19.7.0, if you want real state and Markdown replies on the board |
| **DSH desktop plugin** `dsh-inkfinch` | Opens the original conversation by session ID from a notification; same-title sessions don't get mixed up | DSH desktop, if you want notifications to return to the original conversation |

All plugins live under [`tools/`](tools/README.md) in this repo; see the [plugin docs](tools/README.md) for install, version, and uninstall details. If you only use the phone board with Claude Code, Codex desktop, DSH, or AGY, you don't need any plugin. Codex desktop uses `codex://`; `agy` in the system Terminal is matched by TTY. **pi and OMP are the exceptions: without their own extensions they don't provide real turn state to InkFinch; OMP stays hidden until its extension registers the main session.**

## Voice replies

Pair the phone and Mac once. The board, notifications, transcription and replies share one HTTPS service. Dictate, edit and confirm a follow-up in Claude Code, pi, OMP, DeepSeek Harness or Codex desktop. OMP and pi use their own extensions; DSH needs the 0.2.2 plugin. Codex desktop needs to share its local App Server with InkFinch. Speech recognition uses Qwen3-ASR on Apple Silicon by default. DeepSeek cloud recognition requires a separate opt-in and sends the recording to DeepSeek for paid transcription. [Mac setup](macos/README.md#语音回复) · [Android setup](android/README.md#语音回复)

## Quick start

**You need**: macOS 13+ and an Android 10+ phone or e-ink device on the same trusted LAN. Apple Silicon can use the Mac app directly; Intel Macs build from source. No USB is needed for daily use.

**Just want the phone board first**: do steps 1 and 2; step 3 is optional Mac notifications and plugins.

### 1. Start the background service on the Mac

This is a one-time setup. The background service reads local AI tool session records, serves the phone board, and handles pairing.

**Option A: Mac app (recommended, Apple Silicon + macOS 13+)**

1. Download `InkFinch-macOS-arm64.zip` from [GitHub Releases](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4) and unzip it, or run `bash scripts/build-mac-app.sh` in the project root to build `build/macos/InkFinch.app`.
2. Put `InkFinch.app` in `~/Applications/`. The paths below assume this location; `/Applications/` also works, but adjust paths accordingly.
3. Open `InkFinch.app`. If macOS says it can't verify the developer, follow the [FAQ](#faq); don't disable system security checks.
4. Open 「维护」 (Maintenance) in the main window and install the background service. The first install creates a Python environment and needs network access; it usually takes a few minutes.
5. If it reports that Python 3.12 is missing, run this first:

    ```bash
    brew install uv
    uv python install 3.12
    ```

When it finishes, `curl -fsS http://127.0.0.1:8099/healthz` returning `ok` means the service is running. If the service is offline, open 「维护」 in the Mac app to check status or start it again.

**Option B: background service only (Intel Mac or no Mac app)**

1. Use the same source revision as the Android app.
2. In the project root, run:

    ```bash
    bash scripts/install-server.sh
    ```

The service is installed under `~/.local/share/inkfinch/`, managed by a user-level `launchd` job that starts at login. The installer prefers `~/.local/bin/python3.12`; if it's missing, install it with `brew install uv && uv python install 3.12` as above.

Both options use the same background service; you don't need to install both. **Option B does not include the Mac app, so it has no Mac desktop notifications; use Option A if you want notifications.** Reading DSH local records also needs `zstd`, and viewing tmux panes needs `tmux`; install them as needed:

```bash
brew install zstd   # DSH local records
brew install tmux   # tmux panes
```

### 2. Install the Android app and pair

1. Download the release-signed `InkFinch-0.9.4.apk` from [GitHub Releases](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4), or run `bash scripts/build-apk.sh` locally and copy `android/app/build/outputs/apk/InkFinch.apk` to the phone. Building it yourself requires a local release signing configuration described in the [Android docs](android/README.md#从源码构建).
2. Open the APK from a file manager to install it. Android may ask to "allow apps from this source"; allow it for this install. Release builds use the project's formal signing key; if an older test-signed build is installed, uninstall it once before installing this client.
3. Start pairing under 「手机与设备」 (Phones and Devices) in the Mac app to display the Mac address, certificate fingerprint and six-digit code. With just the background service, run the following commands on the Mac.

    ```bash
    cd ~/.local/share/inkfinch
    ./venv/bin/python -m app.main --pair
    ```

4. Tap「扫描局域网」(Scan LAN), then「连接」(Connect). Compare the fingerprints on both devices. If they match, enter the six-digit code and tap「配对」(Pair). The single-use code expires after five minutes.
5. Allow notifications when the board opens. If there are running sessions, entries will start appearing in the left column.

Enter the Mac’s LAN IP if discovery fails. Both devices need to be on the same LAN with TCP `8100` allowed. Discovery uses UDP `9999`.

### 3. Install optional plugins and enable desktop notifications

This step requires the Mac app (Option A); if you only installed the background service, there are no Mac notifications and you can skip it. Plugins are not required for the board: if you only use the phone board with Claude Code, Codex desktop, DSH, or AGY, you can skip them. See the [plugin docs](tools/README.md) for full details.

#### 3.1 VS Code extension (return to the terminal for Claude Code / pi / agy)

1. Download [inkfinch.terminal-focus-0.0.1.vsix](https://github.com/maliaosaide/InkFinch/releases/download/v0.9.4/inkfinch.terminal-focus-0.0.1.vsix).
2. Open VS Code, go to the Extensions view, click the `...` menu → "Install from VSIX...", and choose the downloaded file.
3. The extension requires VS Code `^1.150.0`; upgrade VS Code if yours is older. The first jump may ask you to confirm opening the link; allow it.

Build from source:

```bash
python3 scripts/build-vscode-extension.py
```

The VSIX is written under `build/`.

#### 3.2 Claude Code Hook (completion / failure / waiting alerts)

Install the VS Code extension from 3.1 first. Then open Claude Code's `settings.json` (user-level `~/.claude/settings.json`, or project-level `.claude/settings.json`) and add the following three events under `hooks`. **Merge into your existing config; don't overwrite other hooks.** The JSON below only shows the new entries; don't replace your whole `settings.json` with it. If an event already has an array, append the new object.

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ],
    "StopFailure": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ],
    "Notification": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ]
  }
}
```

If `InkFinch.app` isn't in `~/Applications/`, change the path in the command. Open a new Claude Code session for the hooks to take effect. To verify: finish tasks in two different terminals, click the notifications in reverse order, and each should return to its own terminal.

#### 3.3 pi extension (turn state / replies / waiting alerts)

1. Use `tools/pi/inkfinch.ts` from this checkout.
2. Put the file in pi's extension directory (the example assumes it's in `~/Downloads`):

    ```bash
    mkdir -p ~/.pi/agent/extensions
    cp ~/Downloads/inkfinch.ts ~/.pi/agent/extensions/
    ```

3. Run `/reload` in pi, or restart pi. Built for pi 1.5.0; don't copy the test files.
4. To return from a Mac notification to the VS Code terminal running pi, install the VS Code extension from 3.1 as well.

#### 3.4 DSH desktop plugin (return to the original conversation by session ID)

Requires Node.js.

1. Use `dsh-inkfinch/` from the matching plugin bundle or `tools/dsh/` from this checkout.
2. Start DeepSeek Harness once, then quit it completely with `⌘Q`.
3. Unzip it, enter the directory, and install:

    ```bash
    cd dsh-inkfinch
    node install.mjs
    ```

4. Reopen DSH and InkFinch. The plugin only installs for the desktop `desktop` configuration; no VS Code or pi extension is needed. Reading DSH local records also needs `zstd` (`brew install zstd`).

#### 3.5 Enable macOS notifications

After installing the plugins you need, go to 「设置」 (Settings) in InkFinch and allow InkFinch notifications in System Settings. Completion, failure, and waiting alerts will then appear on the Mac.

**Final check**: `curl -fsS http://127.0.0.1:8099/healthz` returns `ok`; the phone board shows local sessions; if you installed notification plugins, finishing a task should produce a Mac notification that returns to the original session when clicked.

Closing the window hides the Dock icon and keeps the menu bar icon. Choose **Settings…** from the menu bar to reopen the window on its settings page. Closing the window keeps desktop notifications running. Quitting the Mac app stops Mac notifications only; **stopping the background service** takes the device offline.

## Important notes

These affect how timely alerts are and what the board can show; check them before use:

- **Polling cadence**: the phone checks every 20 seconds by default; set it to 5–120 seconds in the Mac board settings. 5 seconds is more timely but uses more battery. After a reboot, open InkFinch once to resume monitoring.
- **No backfill**: a request resolved between two polls is not re-alerted; the first poll doesn't backfill historical completions. When a session runs multiple turns, only the latest turn is tracked.
- **Visible on the lock screen**: phone and Mac notifications may appear on the lock screen. The board can show project paths, code, replies, and some terminal output.
- **LAN security** — The phone pins the Mac certificate verified during pairing. Verify and pair again if it changes. The Mac console only listens on `127.0.0.1:8099`.

## FAQ

**Can't find the Mac from the phone?**<br>
Enter the Mac’s LAN IP if discovery fails. Both devices need to be on the same LAN with TCP `8100` allowed. Discovery uses UDP `9999`.

**Why don't Codex CLI and pi without the extension show completion alerts?**<br>
In those cases InkFinch can only see the process and a readable tmux pane; "running" doesn't mean a reply is being generated. Install the matching [plugin](tools/README.md) if you need reliable turn state, replies, and waiting alerts.

**macOS won't open InkFinch.app?**<br>
The release only ships an Apple Silicon build signed with a local temporary certificate, not notarized. Build from source instead; don't disable system security checks.

**Will InkFinch send messages or approve actions for me?**<br>
The phone submits a reply only after you review the draft and tap Send. Approve actions in the original tool.

## Development

Build, install, and test commands live in the per-component docs; this is an index. Some linked docs are currently in Chinese.

- [Android client](android/README.md): build the APK, install, notifications, and volume-key tests.
- [Mac app](macos/README.md): Mac app build, background service, notification focus, and limitations.
- [Plugin overview](tools/README.md): choosing and installing the VS Code, pi, and DSH integrations.
- [VS Code extension](tools/vscode/README.md): terminal-focus protocol, install, and uninstall.
- [DSH desktop plugin](tools/dsh/README.md): install, backup, and uninstall.
- [pi extension](tools/README.md#pi-cli): file location, `/reload`, and compatibility.
- [Release assets and SHA-256 checksums](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4): APK, macOS app, and plugins.

## Friendly links

[LINUX DO](https://linux.do/)

## License

This project is licensed under [AGPL-3.0](LICENSE).
