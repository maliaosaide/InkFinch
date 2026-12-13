// 每个窗口的定位逻辑：PID 找唯一终端 → 签发一次性 nonce → 回调 URI 带回 nonce 才显示该终端。
const os = require('node:os');
const path = require('node:path');
const { randomBytes } = require('node:crypto');

const { NonceStore } = require('./nonce-store');
const { startServer } = require('./socket-server');

const EXTENSION_ID = 'inkfinch.terminal-focus';
const NONCE_TTL_MS = 60 * 1000;
// Terminal.processId 在进程还没启动或启动失败时可能永远不返回；只等这么久，之后当作不匹配。
const PID_GRACE_MS = 300;
const FOCUS_PATH = /^\/focus\/([0-9a-f]{32})$/;

/**
 * 每个窗口一份。请求里的 PID 恰好属于一个终端时签发一次性 nonce，
 * 带着这个 nonce 的回调 URI 回到本窗口后才显示该终端。deps 仅供测试注入。
 */
function createTerminalFocus(vscode, deps = {}) {
  const store = deps.store || new NonceStore(NONCE_TTL_MS, deps.now);
  const randomNonce = deps.randomNonce || (() => randomBytes(16).toString('hex'));
  const remote = vscode.env.remoteName !== undefined;
  let server = null;

  // 一行请求 → `{}`，或唯一的 `{pid, uri}`。
  async function answer(line) {
    const pids = remote ? null : parsePids(line);
    const match = pids && await uniqueMatch(vscode.window.terminals, pids);
    if (!match) return {};
    const nonce = randomNonce();
    // asExternalUri 会给 URI 加上本窗口的 windowId，VS Code 据此把回调交回这个窗口。
    let callback;
    try {
      callback = await vscode.env.asExternalUri(
        vscode.Uri.parse(`${vscode.env.uriScheme}://${EXTENSION_ID}/focus/${nonce}`));
    } catch {
      return {};
    }
    store.put(nonce, match);
    // 默认的 toString() 会把 `=` 编码成 %3D，消费方按 `windowId=<数字>` 原样匹配。
    return { pid: match.pid, uri: callback.toString(true) };
  }

  // 回调 URI：nonce 是本窗口签发、没用过、没过期，且终端仍是同一个进程，才显示它。
  async function handleUri(uri) {
    const match = uri.authority === EXTENSION_ID ? FOCUS_PATH.exec(uri.path) : null;
    const ticket = match && store.take(match[1]);
    if (!ticket || !vscode.window.terminals.includes(ticket.terminal)) return;
    if ((await ticket.terminal.processId) !== ticket.pid) return;
    ticket.terminal.show(false);
  }

  function activate(context) {
    context.subscriptions.push(vscode.window.registerUriHandler({ handleUri }));
    // 远程窗口的 window.terminals 混有远程终端，公开 API 分不出哪一个，整个窗口不提供定位。
    if (remote) return;
    try {
      server = startServer(deps.socketDir || path.join(os.homedir(), '.agentdesk', 'vscode'), answer);
    } catch (error) {
      console.error(`[${EXTENSION_ID}] ${error.message}`);
    }
  }

  function deactivate() {
    if (server) server.close();
    server = null;
    store.clear();
  }

  return {
    activate, deactivate, answer, handleUri,
    get socketPath() { return server && server.socketPath; },
  };
}

// 只接受 `{"pids":[正整数,...]}`，其余返回 null。
function parsePids(line) {
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    return null;
  }
  if (!message || typeof message !== 'object' || !Array.isArray(message.pids)) return null;
  const pids = new Set();
  for (const pid of message.pids) {
    if (!Number.isSafeInteger(pid) || pid <= 0) return null;
    pids.add(pid);
  }
  return pids;
}

// 恰好一个终端的进程号在请求里时返回 `{terminal, pid}`，其余返回 null。
async function uniqueMatch(terminals, pids) {
  const matches = [];
  const resolved = await Promise.all(
    terminals.map(async (terminal) => [terminal, await settle(terminal.processId)]));
  for (const [terminal, pid] of resolved) {
    if (pids.has(pid)) matches.push({ terminal, pid });   // 没有返回 PID 的终端不会命中
  }
  return matches.length === 1 ? matches[0] : null;
}

function settle(processId) {
  return Promise.race([
    processId,
    new Promise((resolve) => setTimeout(resolve, PID_GRACE_MS, undefined)),
  ]);
}

module.exports = { createTerminalFocus };
