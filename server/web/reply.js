// 语音回复：受信任的原生容器里才有的草稿、录音与投递状态机。
// 每个会话行一个任务。任务记住用户核对过的目标；行的真实会话变了（例如 Claude /clear
// 复用行 ID）时，旧草稿留在原会话的键下不再属于这一行。回合或引用变了则草稿保留，
// 必须显式重新核对后才可能发送。
/*
 * Draft keying, fill-empty protection and send gating adapted from
 * AltanS/collie web/src/lib/drafts.ts and web/src/lib/send-slot.ts.
 * Message claim adapted from Coolkidlab-Yin/agent-mobile-control
 * claude_chat/api.py. Pending reconciliation follows jayantTang/DSH_Mobile
 * MessagePipeline+Send.swift.
 * MIT License
 * Copyright (c) 2026 Altan Sarisin
 * Copyright (c) 2026 coolkid
 * Copyright (c) 2026 jayanttang
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

const Reply = (() => {
  'use strict';
  const native = typeof window !== 'undefined' && window.InkFinchNative;
  const AUTO_LIMIT = 8;
  const CAPTURING = ['starting', 'record', 'transcribe'];
  const state = {
    jobs: new Map(),       // row.id -> {phase, rowKey, target, captureId, messageId, error…}
    drafts: new Map(),     // 草稿键 -> text
    provider: null,        // 'qwen' | 'deepseek'，原生确认后的当前转写方式
    providerHintShown: false,
    online: true,
  };
  const post = message => native.postMessage(JSON.stringify(message));

  // 草稿键：与配对 Mac、工具、真实会话绑定。没有 conversationKey 的行退回 row.id。
  const keyFor = row => 'draft:' + (row.conversationKey || row.id);

  // 这一行的可见工作状态：回合、运行态、结果、阶段。时间戳类字段不参与。
  const statusKey = row => [row.turnRevision || (row.progress || {}).startedAt || '', row.state, row.outcome || '', (row.progress || {}).phase || ''].join('|');

  function targetOf(row) {
    return {
      rowId: row.id,
      conversationKey: row.conversationKey || null,
      replyRef: (row.reply && row.reply.replyRef) || null,
      turnRevision: row.turnRevision || null,
    };
  }

  // 任务跟随行的真实会话：行换了会话，旧任务的草稿留在旧键下，这一行从新的任务开始。
  function jobFor(row) {
    const key = keyFor(row);
    let job = state.jobs.get(row.id);
    if (!job || job.rowKey !== key) {
      job = {phase: 'read', rowKey: key};
      state.jobs.set(row.id, job);
    }
    return job;
  }

  // 用户核对过的目标与此刻的行不一致（新回合、插件重载或恢复会话）。
  function needsConfirm(job, row) {
    return !!job.target && (!row || !sameTarget(job.target, targetOf(row)));
  }

  function sameTarget(a, b) {
    return !!a && !!b
      && a.rowId === b.rowId
      && a.conversationKey === b.conversationKey
      && a.replyRef === b.replyRef
      && a.turnRevision === b.turnRevision;
  }

  // 返回此刻不能发送的原因；可以发送时返回空串。已提交或结果不明的消息一律锁住。
  function sendSlot(row) {
    if (!native) return '当前看板不支持回复';
    if (!row) return '未选中会话';
    const job = jobFor(row);
    // 结果不明的消息无论收起与否都锁住录音和发送，直到核对或放弃。
    if (job.messageId) return '送达待确认，先核对结果';
    if (!state.online) return '已离线，连接 Mac 后再发送';
    if (row.state === 'waiting') return '请在 Mac 上处理确认请求';
    if (row.state === 'running') return '回合进行中，结束后可回复';
    if (!row.reply || !row.reply.canSend) return (row.reply && row.reply.reason) || '暂时不能回复';
    return '';
  }

  // 能否开始一段新的录音。
  function recordSlot(row) {
    if (!native) return '当前看板不支持回复';
    if (!row || !row.reply) return '该会话仅供查看';
    if (!row.reply.canRecord) return row.reply.reason || '暂时不能回复';
    if (jobFor(row).messageId) return '送达待确认，先核对结果';
    if (!state.online) return '已离线，连接 Mac 后再录音';
    return '';
  }

  function uuid() {
    return (window.crypto && window.crypto.randomUUID)
      ? window.crypto.randomUUID()
      // 旧 WebView 兜底：保持 36 位、8-4-4-4-12 形状，避免原生按格式拒收。
      : 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
        const r = Math.random() * 16 | 0;
        return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16);
      });
  }

  function announce(text) {
    const el = document.getElementById('reply-announce');
    if (el) el.textContent = text;
  }

  // 带草稿的任务回到可编辑状态；目标已变时先进入核对。
  function rest(job, row) {
    job.captureId = null;
    if (job.previousDraft !== undefined) {
      state.drafts.set(job.rowKey, job.previousDraft);
      delete job.previousDraft;
    }
    if (!(state.drafts.get(job.rowKey) || '').trim()) job.phase = 'read';
    else if (job.target && needsConfirm(job, row)) { job.phase = 'verify'; job.error = '目标已变化，请重新核对后再发送'; }
    else job.phase = 'review';
  }

  function start(row) {
    const job = jobFor(row);
    if (recordSlot(row) || CAPTURING.includes(job.phase)) return;
    const draft = state.drafts.get(job.rowKey) || '';
    // 已有草稿的重录：先记住旧稿，转写成功才整段替换，取消或失败则还原。
    job.previousDraft = draft.trim() ? draft : undefined;
    job.retake = !!draft.trim();
    job.error = null;
    job.phase = 'starting';           // 等原生确认后才是真的「录音中」。
    job.captureId = uuid();
    job.target = targetOf(row);
    post({type: 'start', rowId: row.id, conversationKey: job.target.conversationKey,
      replyRef: job.target.replyRef, turnRevision: job.target.turnRevision,
      captureId: job.captureId});
  }

  function stop(job) {
    if (job.phase !== 'record' || !job.captureId) return;
    job.phase = 'transcribe';
    post({type: 'stop', captureId: job.captureId});
  }

  // 用户取消在途录音，或把失败提示收起：回到草稿本身的状态。
  // 结果不明的消息取消时草稿直接丢弃，并通知原生层清掉它保存的那条记录。
  function cancel(job, row) {
    if (CAPTURING.includes(job.phase) && job.captureId) post({type: 'cancel', captureId: job.captureId});
    if (job.phase === 'unknown' && job.messageId) { discard(job); return; }
    job.error = null;
    rest(job, row);
  }

  // 页面隐藏或切换会话时，只取消在途录音，已存在的草稿保持原样。
  function stopAll() {
    for (const [id, job] of state.jobs) {
      if (!CAPTURING.includes(job.phase) || !job.captureId) continue;
      if (job.phase !== 'starting') post({type: 'cancel', captureId: job.captureId});
      rest(job, data.find(row => row.id === id));
    }
  }

  // 显式核对：把任务目标更新为用户此刻看到的行。只解锁编辑，不自动发送。
  function confirm(job, row) {
    job.target = targetOf(row);
    job.error = null;
    job.phase = 'review';
  }

  function send(job, row) {
    const text = (state.drafts.get(job.rowKey) || '').trim();
    if (job.phase !== 'review' || !text || sendSlot(row)) return;
    // 目标只认用户最后一次显式核对。与此刻的行不一致就回到核对，不发出任何消息。
    if (needsConfirm(job, row)) { job.phase = 'verify'; job.error = '目标已变化，请重新核对后再发送'; return; }
    job.phase = 'sending';
    job.error = null;
    job.messageId = uuid();
    post({type: 'send', rowId: row.id, conversationKey: job.target.conversationKey,
      replyRef: job.target.replyRef, turnRevision: job.target.turnRevision,
      messageId: job.messageId, text});
  }

  // 进程重启后恢复一条已提交但结果不明的消息。只在同一真实会话仍在、且内存里没有它的草稿时恢复；
  // 恢复出来的草稿只读，只能用原来的 messageId 查询结果，绝不自动重发。
  function restorePending(message) {
    const row = data.find(x => x.id === message.rowId);
    if (!row || (row.conversationKey || null) !== (message.conversationKey || null)) return;
    const key = keyFor(row);
    if (state.drafts.has(key)) return;
    const job = jobFor(row);
    if (job.phase !== 'read') return;
    state.drafts.set(key, message.text || '');
    Object.assign(job, {
      phase: 'unknown', messageId: message.messageId, restored: true,
      target: {rowId: row.id, conversationKey: row.conversationKey || null,
        replyRef: message.replyRef || null, turnRevision: message.turnRevision || null},
    });
  }

  function receive(message) {
    if (!message || !message.type) return;
    if (message.type === 'restorePending') { restorePending(message); return; }
    if (message.type === 'snapshot') {
      state.online = true;
      if (message.provider && message.provider !== state.provider) {
        state.provider = message.provider;
        if (message.provider === 'deepseek' && !state.providerHintShown) {
          state.providerHintShown = true;
          announce('本次使用 DeepSeek 转写');
        }
      }
    } else if (message.type === 'connection') {
      state.online = message.online !== false;
      announce(state.online ? '' : (message.message || '连接 Mac 中断'));
    }
    const rowOf = job => job.target ? data.find(x => x.id === job.target.rowId) : null;
    for (const job of state.jobs.values()) {
      const match = message.captureId && job.captureId === message.captureId;
      if (match && message.type === 'recording') job.phase = 'record';
      if (match && message.type === 'transcribing') job.phase = 'transcribe';
      if (match && message.type === 'cancelled') rest(job, rowOf(job));
      if (match && message.type === 'transcript') {
        const text = message.text || '';
        if (job.retake) state.drafts.set(job.rowKey, text);     // 重录替换整段旧稿。
        else if (!(state.drafts.get(job.rowKey) || '').trim()) state.drafts.set(job.rowKey, text);
        delete job.previousDraft;
        job.retake = false;
        job.captureId = null;
        if (text.trim()) rest(job, rowOf(job));
        else { job.phase = 'failed'; job.error = '没有听清，请重新录音'; }
      }
      if (match && message.type === 'captureError') {
        job.captureId = null;
        job.phase = 'failed';
        job.error = message.message || '转写失败，请重试';
      }
      if (message.type === 'receipt' && job.messageId && job.messageId === message.messageId) {
        const row = rowOf(job);
        if (message.status === 'confirmed') {
          job.messageId = null;
          job.restored = false;
          // 快速任务的完成事件可能先于回执抵达，保留此时已经更新的任务状态。
          job.sentKey = row && row.turnRevision === job.target.turnRevision ? statusKey(row) : '';
          job.phase = job.sentKey ? 'sent' : 'read';
          state.drafts.delete(job.rowKey);
          announce('已送达');
        } else if (message.status === 'rejected') {
          job.error = message.message || '发送被拒绝';
          job.restored = false;
          job.messageId = null;
          rest(job, row);
        } else if (message.status === 'unknown') {
          job.phase = 'unknown';
        }
        // accepted/claimed 只代表投递进度，不改变界面阶段。
      }
    }
  }

  function discard(job) {
    // 已提交但结果不明的消息，原生层保存着同一张记录，要一起清掉。
    if (job.messageId) post({type: 'discard', messageId: job.messageId});
    state.drafts.delete(job.rowKey);
    job.phase = 'read';
    job.folded = null;
    job.error = null;
    job.messageId = null;
    job.restored = false;
  }

  const saveDraft = (job, text) => state.drafts.set(job.rowKey, text);

  return {native: !!native, state, jobFor, keyFor, targetOf, sameTarget, needsConfirm, sendSlot,
    start, stop, cancel, stopAll, confirm, send, receive, discard, saveDraft, AUTO_LIMIT, recordSlot,
    statusKey};
})();

// 覆盖层：只重建自身小容器，编辑器节点尽量复用，避免打字时整页重绘。
const Dock = (() => {
  'use strict';
  const dock = () => document.getElementById('dock');
  const reader = () => document.getElementById('detail');
  const OPEN = ['review', 'verify', 'sending', 'unknown', 'discard', 'failed'];
  const COMPOSE = ['review', 'verify', 'sending', 'unknown'];
  let lines = 4;           // 当前显示行数（随可视高度收紧）
  let wantedLines = 4;     // 用户选定的行数，键盘收起后恢复
  let pressedLines = 4;    // 轻点展开前的行数，再点时恢复
  let limit = 8;
  let open = false;

  const ICON = (symbol, size, width) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' + width + '" '
    + 'stroke-linecap="round" stroke-linejoin="round" width="' + size + '" height="' + size + '" aria-hidden="true">' + symbol + '</svg>';
  const MIC = '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>'
    + '<path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/>';
  const STOP = '<rect width="12" height="12" x="6" y="6" rx="1" stroke-width="2.5"/>';
  const PENCIL = '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'
    + '<path d="m15 5 4 4"/>';
  const AUDIO = '<path d="M2 10v3"/><path d="M6 6v11"/><path d="M10 3v18"/><path d="M14 8v7"/><path d="M18 5v13"/><path d="M22 10v3"/>';
  const CHEVRON = '<path d="m6 9 6 6 6-6"/>';
  const FAB = (action, label, symbol) =>
    '<button type="button" class="fab" data-action="' + action + '" aria-label="' + label + '">' + ICON(symbol, 21, 1.85) + '</button>';
  const SMALL = (action, label) =>
    '<button type="button" class="small" data-action="' + action + '"><span>' + label + '</span></button>';
  const BUTTON = (action, label, style) =>
    '<button type="button" class="btn ' + style + '" data-action="' + action + '">' + label + '</button>';
  // 所有来自原生层或会话的文本都经过 esc()，只以文本呈现。
  const hint = (message, alert) => '<div class="hint' + (alert ? ' alert' : '') + '"' + (alert ? ' role="alert"' : '') + '>' + esc(message) + '</div>';

  function html(job, row) {
    const blocked = Reply.sendSlot(row);
    const held = (Reply.state.drafts.get(job.rowKey) || '').trim() !== '';
    const kind = esc((row.kind || '').toLowerCase());
    const title = esc(row.title || '');
    // 没有终端号的会话（桌面端等）用真实会话键的短后缀区分同名会话。
    const where = row.tty || (row.conversationKey ? '会话 ' + row.conversationKey.slice(-6) : '位置未知');
    const tty = esc(where);
    const target = '回复 ' + kind + ' · ' + title + ' · ' + tty;
    const address = '<span>回复 ' + kind + ' · <span class="target-title">' + title + ' · </span>' + tty + '</span>';
    open = OPEN.includes(job.phase);
    const composing = COMPOSE.includes(job.phase);
    // 「已送达」显示在右上角；这里按待机处理，能回复时直接给出麦克风。
    if (job.phase === 'read' || job.phase === 'sent') {
      if (held) return FAB('expand', job.folded === 'unknown' ? '查看待确认消息' : '继续编辑草稿', PENCIL);
      if (!Reply.recordSlot(row)) return FAB('record', '开始语音回复', MIC);
      return '';
    }
    if (job.phase === 'starting') return '<div class="strip">' + SMALL('cancel', '取消') + hint('正在启动…') + '</div>';
    if (job.phase === 'record') {
      return '<div class="strip">' + SMALL('cancel', '取消')
        + '<span class="recording">' + ICON(AUDIO, 18, 2) + '录音中</span>'
        + FAB('stop', '停止录音并转写', STOP) + '</div>';
    }
    if (job.phase === 'transcribe') return '<div class="strip">' + SMALL('cancel', '取消') + hint('正在 Mac 上转写…') + '</div>';
    if (job.phase === 'failed') {
      return '<div class="recipient"><strong>' + target + '</strong></div>'
        + '<div class="actions">' + hint(job.error || '没有听清，请重新录音', true) + SMALL('cancel', '取消') + SMALL('record', '重录') + '</div>';
    }
    if (job.phase === 'discard') {
      return '<div class="recipient"><strong>' + target + '</strong></div>'
        + '<div class="actions">' + hint('丢弃这条草稿？') + BUTTON('keep', '保留', '') + BUTTON('discard', '丢弃', 'primary') + '</div>';
    }
    const recipient = job.phase === 'sending'
      ? '<span class="destination">' + address + '</span>'
      : '<button type="button" class="destination" data-action="fold" aria-label="收起草稿，' + target + '">'
        + address + ICON(CHEVRON, 14, 2.15) + '</button>';
    let controls = hint('正在发送…');
    if (job.phase === 'review') controls = SMALL('cancel', '取消') + SMALL('record', '重录') + SMALL('send', '发送');
    if (job.phase === 'verify') controls = SMALL('cancel', '取消') + SMALL('record', '重录') + SMALL('check', '核对目标');
    // 结果不明：只能查原消息，或明确放弃（同时清掉原生层保存的记录）。不能重发。
    if (job.phase === 'unknown') controls = SMALL('cancel', '取消') + SMALL('check', '核对结果');
    let content = '<button type="button" class="grip" aria-controls="reply-editor" aria-expanded="false" aria-label="调整草稿高度"><span aria-hidden="true"></span></button>'
      + '<div class="toolbar">' + recipient + '<div class="controls">' + controls + '</div></div>'
      + '<textarea id="reply-editor" aria-label="回复草稿" spellcheck="false" maxlength="2000"'
      + (job.phase === 'review' ? '' : ' readonly') + '></textarea>';
    if (job.phase === 'verify') content += hint(job.error || '目标已变化，请重新核对后再发送', true);
    if (job.error && job.phase === 'review') content += hint(job.error, true);
    if (blocked && job.phase === 'review') content += hint(blocked + '，草稿已保留。', true);
    if (job.phase === 'unknown') content += hint('尚未确认送达，请勿重发');
    return content;
  }

  // 按可视高度限制行数；键盘弹出后收紧，收起后回到用户选定的行数。
  function fitDraft() {
    const box = dock();
    const editor = box.querySelector('#reply-editor');
    if (!editor) return null;
    const height = parseFloat(getComputedStyle(editor).lineHeight) || 24;
    const fixed = box.offsetHeight - editor.offsetHeight + 12;
    const pane = reader();
    limit = Math.max(2, Math.min(Reply.AUTO_LIMIT, Math.floor((pane.clientHeight - fixed - 48) / height)));
    lines = Math.max(2, Math.min(limit, wantedLines));
    editor.style.height = 'calc(' + lines + ' * 1.4em + 12px)';
    pane.style.setProperty('--reply-clearance', (box.offsetHeight + 18) + 'px');
    const grip = box.querySelector('.grip');
    grip.setAttribute('aria-label', '调整草稿高度，当前 ' + lines + ' 行。上下拖动，或轻点' + (lines === limit ? '恢复' : '展开'));
    grip.setAttribute('aria-expanded', String(lines === limit));
    return {height, lines, limit};
  }

  function bindGrip(grip) {
    let drag = null;
    let moved = false;
    grip.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0 || drag) return;
      event.preventDefault();
      moved = false;
      drag = {pointer: event.pointerId, y: event.clientY, ...fitDraft()};
      const bounds = grip.getBoundingClientRect();
      grip.style.setProperty('--press-x', ((event.clientX - bounds.left) / bounds.width * 100) + '%');
      grip.setAttribute('data-dragging', '');
      grip.setPointerCapture(event.pointerId);
    });
    grip.addEventListener('pointermove', event => {
      if (!drag || drag.pointer !== event.pointerId) return;
      const delta = drag.y - event.clientY;
      if (Math.abs(delta) < 6 && !moved) return;
      moved = true;
      const next = Math.min(drag.limit, Math.max(2, drag.lines + Math.round(delta / drag.height)));
      if (next !== lines) { wantedLines = next; fitDraft(); }
    });
    const end = event => {
      if (!drag || drag.pointer !== event.pointerId) return;
      if (event.type === 'pointercancel') { wantedLines = drag.lines; fitDraft(); }
      grip.removeAttribute('data-dragging');
      drag = null;
    };
    grip.addEventListener('pointerup', end);
    grip.addEventListener('pointercancel', end);
    grip.addEventListener('lostpointercapture', end);
    // 轻点分隔线：已到上限就回到上次高度，否则展开到上限。
    grip.addEventListener('click', event => {
      event.stopPropagation();
      if (moved && event.detail) { moved = false; return; }
      if (!fitDraft()) return;
      if (wantedLines === limit) wantedLines = Math.max(2, Math.min(pressedLines, limit - 1));
      else {
        pressedLines = wantedLines;
        wantedLines = limit;
      }
      fitDraft();
    });
    grip.addEventListener('keydown', event => {
      if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const size = fitDraft();
      if (!size) return;
      const next = event.key === 'Home' ? 2 : event.key === 'End' ? limit
        : lines + (event.key === 'ArrowUp' ? 1 : -1);
      wantedLines = Math.min(limit, Math.max(2, next));
      fitDraft();
    });
  }

  function wire(job, row) {
    const box = dock();
    const edit = box.querySelector('#reply-editor');
    if (edit) {
      edit.value = Reply.state.drafts.get(job.rowKey) || '';
      bindGrip(box.querySelector('.grip'));
      fitDraft();
      const send = box.querySelector('[data-action="send"]');
      const updateSend = () => { if (send) send.disabled = !!Reply.sendSlot(row) || !edit.value.trim(); };
      updateSend();
      edit.addEventListener('input', () => { Reply.saveDraft(job, edit.value); updateSend(); });
    }
    const record = box.querySelector('[data-action="record"]');
    if (record) record.disabled = !!Reply.recordSlot(row);

    // 事件委托：每次点击都按此刻选中的行取任务，不在闭包里留旧的行对象。
    box.onclick = event => {
      const control = event.target.closest('[data-action]');
      const current = data.find(x => x.id === sel);
      if (!control || control.disabled || !current) return;
      const job = Reply.jobFor(current);
      switch (control.dataset.action) {
        case 'record': Reply.start(current); render(); break;
        case 'stop': Reply.stop(job); render(); break;
        case 'cancel':
          if (job.phase === 'review' && (Reply.state.drafts.get(job.rowKey) || '').trim()) job.phase = 'discard';
          else Reply.cancel(job, current);
          render();
          break;
        case 'keep': job.phase = 'review'; render(); break;
        case 'discard': Reply.discard(job); render(); break;
        case 'fold': job.folded = job.phase === 'unknown' ? 'unknown' : null; job.phase = 'read'; render(); break;
        case 'expand': job.phase = job.folded === 'unknown' ? 'unknown' : 'review'; render(); break;
        case 'send': Reply.send(job, current); render(); break;
        case 'check':
          if (job.phase === 'verify') Reply.confirm(job, current);
          else if (job.messageId) nativePost({type: 'check', messageId: job.messageId});
          render();
          break;
      }
    };
    const focus = box.querySelector('[data-action="fold"], [data-action="expand"], [data-action="stop"], [data-action="send"], [data-action="keep"]');
    if (focus && !box.contains(document.activeElement)) focus.focus({preventScroll: true});
  }

  function render() {
    const box = dock();
    if (!box || !Reply.native) return;
    const row = data.find(x => x.id === sel);
    // 没有选中行，或只读行（快照里没有 reply）不画入口；在途录音的控件继续保留。
    if (!row || (!row.reply && Reply.jobFor(row).phase === 'read')) {
      if (box.innerHTML) box.innerHTML = '';
      if (open) { open = false; box.dataset.open = 'false'; box.dataset.compose = 'false'; }
      if (box.dataset.structure) box.dataset.structure = '';
      return;
    }
    const job = Reply.jobFor(row);
    // 快照里回合或引用变了：还没发出的草稿需要重新核对才可发送。
    // 已提交的（sending / unknown）目标已经交出去，不回头核对，等它自己的回执。
    if (job.phase === 'review' && Reply.needsConfirm(job, row)) job.phase = 'verify';
    const focusDraft = document.activeElement === box.querySelector('#reply-editor');
    const edit = box.querySelector('#reply-editor');
    const blocked = Reply.sendSlot(row);
    const composing = COMPOSE.includes(job.phase);
    // 结构键：目标 + 阶段 + 禁发条件。正文不参与，打字不重建。
    const structure = [row.id, job.rowKey, job.phase, blocked, job.error || '', row.reply?.canRecord].join('|');
    if (box.dataset.structure !== structure) {
      box.dataset.structure = structure;
      box.innerHTML = html(job, row);
      if (box.dataset.open !== String(open)) box.dataset.open = String(open);
      if (box.dataset.compose !== String(composing)) box.dataset.compose = String(composing);
      wire(job, row);
    } else if (!focusDraft && edit && edit.value !== (Reply.state.drafts.get(job.rowKey) || '')) {
      edit.value = Reply.state.drafts.get(job.rowKey) || '';
    }
  }

  if (typeof window !== 'undefined') window.addEventListener('resize', () => { if (open) fitDraft(); });
  return {render, fitDraft};
})();
