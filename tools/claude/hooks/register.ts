// Claude Code 2.1.346 的 Mod：把墨雀手机看板发来的文字投递到当前交互会话，并即时上报回合状态。
//
// 只用宿主提供的接口：$.http.fetch 走本机 Unix 套接字，$.prompt.submit 提交为用户的原话。
// 不读写任何文件，不调用模型。服务端没有运行时整套逻辑保持安静。
//
// 宿主只在 on(..., ($, e, next) => {...}) 的钩子体里绑定 `$`，写在钩子里的嵌套函数也拿得到。
// 模块顶层的函数拿不到它，把它传给别的函数会被拒绝加载。所以 `$.` 调用都留在各自的钩子里，
// 文件顶部只放不依赖宿主的纯计算。
import type { Register } from 'claude-code';

const HOST = 'http://inkfinch.local';
const POLL_MS = 1000;
// 服务端的回执窗口是 30 秒。留出余量，赶在服务端判定超时之前给出结论。
const CLAIM_DEADLINE_MS = 25_000;
// 登记冲突多半是旧实例的租约还没过期，等一个租约周期再试。
const CONFLICT_BACKOFF_MS = 32_000;

type Instance = { instanceId: string; nonce: string };
// submitted：宿主已收下文字。turnSeen：主会话随后开始了一轮。两者都成立才能确认送达。
type Claim = {
  messageId: string;
  ticket: string;
  text: string;
  at: number;
  submitted: boolean;
  turnSeen: boolean;
  turnText: string;
};
type Event = { status: number; text: string };

function freshId() {
  return crypto.randomUUID();
}

// 服务端每次轮询都会清掉缺省的字段，所以状态、等待类型和回合结果每次都一起发。
function view(instance: Instance, turnId: string, status: string, waitingFor: string | undefined,
              outcome: string | undefined, editorEmpty: boolean) {
  const body: Record<string, unknown> = {
    instanceId: instance.instanceId,
    nonce: instance.nonce,
    turnId,
    idle: status === 'idle',
    editorEmpty,
    state: status === 'busy' ? 'running' : status,
  };
  if (status === 'waiting') {
    body.kind = waitingFor === 'permission prompt' || waitingFor === 'sandbox request' ? 'approval'
      : waitingFor === 'input needed' ? 'input' : 'choice';
  }
  if (status === 'idle' && outcome) body.outcome = outcome;
  return body;
}

export const register: Register = (on) => {
  let socketPath = '';
  let instance: Instance | null = null;
  let sessionId = '';
  let turnId = freshId();
  let outcome: 'completed' | 'failed' | 'interrupted' | undefined;
  // undefined 表示还没有从宿主读到状态。读不到就不能当作空闲。
  let status: 'busy' | 'waiting' | 'idle' | undefined;
  let waitingFor: string | undefined;
  let boxText = '';
  let claim: Claim | null = null;
  let timer: { cancel: () => void } | null = null;
  let ticking = false;
  let conflictAt: number | null = null;

  // idle 只说明没有回合在跑。可投递还要求编辑框为空、没有在途消息。
  function deliverable() {
    return instance !== null && claim === null && status === 'idle' && boxText === '';
  }

  on('session.start', async ($, e, next) => {
    // 定时器只在第一次进入交互会话时建一次。/clear、恢复会换会话 ID 但不再触发 session.start，
    // 所以它不随 session.end 停止，靠每轮重新读取身份跟上当前会话。
    if (e.isInteractive && !timer) {
      const home = await $.env.get('HOME');
      socketPath = home ? home + '/.agentdesk/reply/reply.sock' : '';
      timer = $.clock.every(POLL_MS, async () => {
        if (ticking || !socketPath) return;
        ticking = true;
        try {
          const id = await $.session.id();
          if (id !== sessionId) {
            sessionId = id;
            instance = null;
            turnId = freshId();
          }
          const info = await $.session.info();
          status = info.state?.status;
          waitingFor = info.state?.waitingFor;
          boxText = (await $.prompt.read()).text;
          const now = await $.clock.now();
          const body = () => view(instance!, turnId, status ?? 'busy', waitingFor, outcome, boxText === '');

          if (!instance) {
            // 同一真实会话已有别的实例时不猜测投给谁，等它的租约过期再登记。
            if (conflictAt === null || now - conflictAt >= CONFLICT_BACKOFF_MS) {
              const reply = await $.http.fetch(HOST + '/register', {
                method: 'POST', socketPath, timeoutMs: 5000,
                headers: { 'content-type': 'application/json' },
                body: JSON.stringify({
                  tool: 'claude', sessionId, turnId, idle: status === 'idle', editorEmpty: boxText === '',
                }),
              });
              if (reply.status === 200) {
                conflictAt = null;
                const data = JSON.parse(reply.text) as Partial<Instance>;
                if (typeof data.instanceId === 'string' && typeof data.nonce === 'string') {
                  instance = { instanceId: data.instanceId, nonce: data.nonce };
                }
              } else if (reply.status === 409) {
                conflictAt = now;
              }
            }
            return;
          }

          const held = claim;
          if (held && now - held.at >= CLAIM_DEADLINE_MS) {
            // 宿主始终没有以这段文字开始新一轮，结果不可知。
            claim = null;
            await $.http.fetch(HOST + '/ack', {
              method: 'POST', socketPath, timeoutMs: 5000,
              headers: { 'content-type': 'application/json' },
              body: JSON.stringify({
                ...body(), messageId: held.messageId, ticket: held.ticket, outcome: 'unknown', reason: '宿主没有开始新一轮',
              }),
            });
            return;
          }

          const reply = await $.http.fetch(HOST + '/poll', {
            method: 'POST', socketPath, timeoutMs: 5000,
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify(body()),
          });
          if (reply.status === 404) {
            instance = null;            // 服务重启或租约过期：下一轮重新登记。
            claim = null;
          } else if (reply.status === 409) {
            instance = null;
            claim = null;
            conflictAt = now;
          } else if (reply.status === 200 && deliverable()) {
            const data = JSON.parse(reply.text) as { messageId: string | null; text?: string; ticket?: string };
            if (typeof data.messageId === 'string' && typeof data.text === 'string' && typeof data.ticket === 'string') {
              // 轮询期间宿主状态可能已经变了。提交前重新读一遍身份、状态和输入框。
              const sameSession = await $.session.id() === sessionId;
              const again = (await $.session.info()).state?.status;
              const box = (await $.prompt.read()).text;
              if (!sameSession || again !== 'idle' || box !== '') {
                await $.http.fetch(HOST + '/ack', {
                  method: 'POST', socketPath, timeoutMs: 5000,
                  headers: { 'content-type': 'application/json' },
                  body: JSON.stringify({
                    ...view(instance, turnId, again ?? 'busy', waitingFor, undefined, box === ''),
                    messageId: data.messageId, ticket: data.ticket, outcome: 'rejected', reason: '领取后会话状态已变化',
                  }),
                });
                return;
              }
              claim = {
                messageId: data.messageId, ticket: data.ticket, text: data.text,
                at: now, submitted: false, turnSeen: false, turnText: '',
              };
              // 回合可能在 submit 返回前就开始了，turn.start 钩子会先记下证据。
              const result = await $.prompt.submit({ text: data.text, asUser: true });
              const current = claim;
              if (current && current.messageId !== data.messageId) return;
              if ('drop' in result) {
                claim = null;
                await $.http.fetch(HOST + '/ack', {
                  method: 'POST', socketPath, timeoutMs: 5000,
                  headers: { 'content-type': 'application/json' },
                  body: JSON.stringify({
                    ...body(), messageId: data.messageId, ticket: data.ticket, outcome: 'rejected', reason: '宿主拒绝了这条消息',
                  }),
                });
                return;
              }
              // {text}：文字已进入会话。主会话以这段文字开始新一轮后才算送达。
              if (!claim) return;
              claim.submitted = true;
              if (claim.turnSeen) {
                const done = claim;
                claim = null;
                const same = done.turnText === done.text;
                await $.http.fetch(HOST + '/ack', {
                  method: 'POST', socketPath, timeoutMs: 5000,
                  headers: { 'content-type': 'application/json' },
                  body: JSON.stringify({
                    ...body(), messageId: done.messageId, ticket: done.ticket,
                    outcome: same ? 'confirmed' : 'unknown', reason: same ? undefined : '回合由其他输入开始',
                  }),
                });
              }
            }
          }
        } catch {
          // 套接字不存在或服务未响应：保持安静，稍后再试。
        } finally {
          ticking = false;
        }
      });
    }
    return next(e);
  });

  on('turn.start', async ($, e, next) => {
    if (e.agentId !== undefined) return next(e);     // 子任务的回合不属于主会话。
    turnId = e.turnId;
    outcome = undefined;
    const held = claim;
    if (held) {
      held.turnSeen = true;
      held.turnText = e.text;
      // 提交还没返回时回合已由别的输入开始：无法确定我们的消息去了哪里。
      if (held.submitted || held.turnText !== held.text) {
        claim = null;
        // 文字相同才算这条消息开始的回合。别的输入抢先开始时，无法确定它去了哪里。
        const same = e.text === held.text;
        await $.http.fetch(HOST + '/ack', {
          method: 'POST', socketPath, timeoutMs: 5000,
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            ...view(instance ?? { instanceId: held.messageId, nonce: '' }, turnId, 'busy', undefined, undefined, boxText === ''),
            messageId: held.messageId, ticket: held.ticket,
            outcome: same ? 'confirmed' : 'unknown', reason: same ? undefined : '回合由其他输入开始',
          }),
        }).catch(() => undefined);
      }
    }
    if (instance) {
      await $.http.fetch(HOST + '/report', {
        method: 'POST', socketPath, timeoutMs: 5000,
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(view(instance, turnId, 'busy', undefined, undefined, boxText === '')),
      }).catch(() => undefined);
    }
    return next(e);
  });

  on('turn.complete', async ($, e, next) => {
    if (e.agentId !== undefined) return next(e);
    outcome = e.reason === 'answer' ? 'completed'
      : e.reason === 'aborted' ? 'interrupted' : 'failed';
    status = 'idle';
    waitingFor = undefined;
    if (instance) {
      await $.http.fetch(HOST + '/report', {
        method: 'POST', socketPath, timeoutMs: 5000,
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(view(instance, turnId, 'idle', undefined, outcome, boxText === '')),
      }).catch(() => undefined);
    }
    return next(e);
  });

  on('session.state', async ($, e, next) => {
    status = e.status;
    waitingFor = e.waitingFor;
    if (instance) {
      await $.http.fetch(HOST + '/report', {
        method: 'POST', socketPath, timeoutMs: 5000,
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(view(instance, turnId, status, waitingFor, outcome, boxText === '')),
      }).catch(() => undefined);
    }
    return next(e);
  });

  on('prompt.change', async ($, e, next) => {
    boxText = e.text;
    return next(e);
  });

  on('session.end', async ($, e, next) => {
    // 退出、/clear、恢复或插件卸载：当前实例立即失效。定时器留给同一个进程里的下一个会话。
    const held = claim;
    claim = null;
    if (held && instance) {
      await $.http.fetch(HOST + '/ack', {
        method: 'POST', socketPath, timeoutMs: 5000,
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          ...view(instance, turnId, 'idle', undefined, undefined, boxText === ''),
          messageId: held.messageId, ticket: held.ticket,
          outcome: 'unknown', reason: '会话在回合开始前结束',
        }),
      }).catch(() => undefined);
    }
    instance = null;
    sessionId = '';
    turnId = freshId();
    outcome = undefined;
    status = undefined;
    if (e.reason === 'unload') {
      // 插件被关闭或卸载，这个进程里不再工作。
      timer?.cancel();
      timer = null;
      socketPath = '';
    }
    return next(e);
  });
};
