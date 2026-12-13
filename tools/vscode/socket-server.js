// 本机 Unix 套接字监听：一条连接只处理一行请求。不依赖 vscode。
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const { randomBytes } = require('node:crypto');

const LOG_PREFIX = '[inkfinch.terminal-focus]';
const MAX_REQUEST_BYTES = 4096;
// 一条连接从建立到回答的时限，要短于 server/app/terminal_focus.py 里客户端的 1 秒。
const REQUEST_TIMEOUT_MS = 800;

/**
 * 在 `dir/<扩展宿主 PID>-<随机数>.sock` 上监听。
 * 把请求的第一行交给 `onRequest(line)`，返回值作为一行 JSON 回给对方后关闭连接。
 * 只删除自己创建的套接字文件。
 */
function startServer(dir, onRequest) {
  const socketPath = path.join(
    ensurePrivateDir(dir), `${process.pid}-${randomBytes(8).toString('hex')}.sock`);
  const server = net.createServer();
  let bound = false;

  const removeSocket = () => {
    try {
      if (bound && fs.lstatSync(socketPath).isSocket()) fs.unlinkSync(socketPath);
    } catch {
      // 文件已经不在了，无需清理。
    }
  };
  const close = () => {
    process.removeListener('exit', removeSocket);
    if (server.listening) server.close();
    removeSocket();
  };

  server.on('connection', (socket) => serve(socket, onRequest));
  server.on('listening', () => { bound = true; });
  server.on('error', (error) => {
    console.error(`${LOG_PREFIX} 无法监听 ${socketPath}：${error.message}`);
    close();
  });
  process.on('exit', removeSocket);
  server.listen(socketPath);

  return { socketPath, close };
}

// 目录不存在则以 0700 创建；已存在则收紧到 0700。用 lstat，不跟随符号链接。
function ensurePrivateDir(dir) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const stat = fs.lstatSync(dir);
  if (!stat.isDirectory()) throw new Error(`${dir} 不是普通目录`);
  if ((stat.mode & 0o777) !== 0o700) fs.chmodSync(dir, 0o700);
  return dir;
}

// 一条连接只回答一次；超时、超长或处理失败一律回 `{}`。
function serve(socket, onRequest) {
  let buffer = Buffer.alloc(0);
  let accepted = false;   // 已交出第一行，之后到达的数据一律忽略
  let finished = false;   // 已回答或对端已断开，不再回答

  const finish = () => {
    finished = true;
    clearTimeout(timer);
  };
  const reply = (payload) => {
    if (finished) return;
    finish();
    socket.end(`${JSON.stringify(payload)}\n`);
  };
  const timer = setTimeout(() => reply({}), REQUEST_TIMEOUT_MS);

  socket.on('data', (chunk) => {
    if (accepted) return;
    buffer = Buffer.concat([buffer, chunk]);
    const end = buffer.indexOf(0x0a);
    if (end > MAX_REQUEST_BYTES) return reply({});
    if (end === -1) {
      if (buffer.length > MAX_REQUEST_BYTES) reply({});
      return;
    }
    accepted = true;
    const line = buffer.subarray(0, end).toString('utf8');
    Promise.resolve().then(() => onRequest(line)).then(reply, () => reply({}));
  });
  // 没有 'error' 监听时，对端异常断开会让进程崩溃。
  socket.on('error', () => socket.destroy());
  socket.on('close', finish);
}

module.exports = { startServer };
