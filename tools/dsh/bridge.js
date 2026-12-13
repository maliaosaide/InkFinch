import { randomBytes } from 'node:crypto';
import { lstatSync, mkdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { join } from 'node:path';

export const sessionPattern = /^session-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const results = new Set(['selected', 'missing', 'archived', 'unavailable']);

// 点击由本机套接字发起，DSH 的已认证界面只能领取和确认，不接受网页指定跳转目标。
export function createBridge() {
  let pending, waiter;
  function finish(status) {
    if (!pending) return;
    clearTimeout(pending.timer);
    pending.reply(status);
    pending = undefined;
  }
  function deliver() {
    if (!waiter || !pending || pending.claimed) return;
    waiter({ ticket: pending.ticket, expires: pending.expires });
  }
  function request(sessionId, reply) {
    if (typeof sessionId !== 'string' || !sessionPattern.test(sessionId)) return reply('unavailable');
    finish('superseded');
    const ticket = randomBytes(16).toString('hex');
    const cancel = () => { if (pending?.ticket === ticket) finish('unavailable'); };
    pending = { sessionId, reply, ticket, expires: Date.now() + 7000, timer: setTimeout(cancel, 7000) };
    deliver();
    return cancel;
  }
  // connection.fetch 的精确路由由 DSH 限制为已登录的 owner。
  async function fetch(request) {
    const {signal} = request;
    const payload = await request.json().catch(() => null);
    if (pending && Date.now() >= pending.expires) finish('unavailable');
    if (payload?.method === 'claim') {
      // 窗口启动或恢复焦点期间可能又点了别的通知，只交付仍有效的那一次。
      if (!pending || pending.claimed || payload.ticket !== pending.ticket) return Response.json(null);
      pending.claimed = true;
      return Response.json(pending.sessionId);
    }
    if (payload?.method === 'ack') {
      if (pending?.claimed && payload.ticket === pending.ticket && results.has(payload.status)) finish(payload.status);
      return Response.json(null);
    }
    if (payload?.method !== 'take') return new Response(null, {status: 400});
    const value = await new Promise(resolve => {
      if (signal.aborted) return resolve(null);
      waiter?.(null);
      const stop = () => done(null);
      const timer = setTimeout(stop, 15000);
      function done(value) {
        clearTimeout(timer);
        signal.removeEventListener('abort', stop);
        waiter = undefined;
        resolve(value);
      }
      waiter = done;
      signal.addEventListener('abort', stop, {once: true});
      deliver();
    });
    return Response.json(value);
  }
  return { request, fetch, close() { waiter?.(null); finish('unavailable'); } };
}

export function listen(directory, bridge) {
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const stat = lstatSync(directory);
  if (!stat.isDirectory() || stat.uid !== process.getuid() || (stat.mode & 0o077)) {
    throw new Error('墨雀通知目录必须是当前用户的私有目录');
  }
  const path = join(directory, `${process.pid}-${randomBytes(8).toString('hex')}.sock`);
  const server = createServer(socket => {
    let buffer = '', submitted = false;
    socket.setEncoding('utf8');
    socket.setTimeout(8000, () => socket.destroy());
    socket.on('error', () => socket.destroy());
    function reply(status) { if (!socket.destroyed) socket.end(JSON.stringify({status}) + '\n'); }
    socket.on('data', chunk => {
      if (submitted) return;
      buffer += chunk;
      if (buffer.length > 256) { submitted = true; return reply('unavailable'); }
      if (!buffer.includes('\n')) return;
      submitted = true;
      let input;
      try { input = JSON.parse(buffer); } catch { return reply('unavailable'); }
      const cancel = bridge.request(input?.sessionId, reply);
      if (cancel) socket.once('close', cancel);
    });
  });
  server.on('error', () => console.warn('墨雀：无法启动 DSH 通知定位'));
  server.listen(path);
  return {server, path, close() {
    bridge.close();
    if (server.listening) server.close();
  }};
}
