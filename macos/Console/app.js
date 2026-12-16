/*
 * 墨雀控制台 — 页面状态、原生桥接流程与交互。
 * 只通过 NS.bridge 的固定动作访问本机宿主；不发起网络请求，不保存任何凭据或配对码。
 */
(function () {
  'use strict';

  const NS = window.InkFinchConsole;
  if (!NS || !NS.bridge || !NS.ui || !NS.views) return;
  const bridge = NS.bridge;
  const ui = NS.ui;
  const views = NS.views;

  const ROUTES = ['overview', 'board', 'integrations', 'phone', 'voice', 'maintenance', 'settings'];
  const WRITABLE_INTEGRATIONS = ['claude', 'pi', 'omp', 'dsh', 'codex'];

  const el = {
    appShell: document.getElementById('app-shell'),
    view: document.getElementById('view'),
    main: document.getElementById('main'),
    sideStatus: document.getElementById('side-status'),
    banner: document.getElementById('global-banner'),
    boardStage: document.getElementById('board-stage'),
    boardFrame: document.getElementById('board-frame'),
    modalRoot: document.getElementById('modal-root'),
    toastRegion: document.getElementById('toast-region')
  };

  const state = {
    route: routeFromHash(),
    snap: null,
    loading: true,
    snapError: '',
    pending: null,
    pendingFocus: null,
    modalOpen: false,
    needsRender: false,
    logs: { out: [], err: [] },
    logsLoaded: false,
    logsLoading: false,
    logsError: '',
    logsUpdatedAt: '',
    logTab: 'out',
    diagRunning: false,
    diagResult: null,
    integrationErrors: {},
    pairing: null,
    pairExpired: false,
    pollDraft: null,
    pollError: '',
    highlightIntegration: null
  };

  let snapSeq = 0;
  let minSnapSeq = 0;
  let snapshotBusy = false;
  let boardBusy = false;
  let boardQueued = false;
  let toastTimer = null;
  let pairTimer = null;

  // ---------- 基础工具 ----------

  function routeFromHash() {
    const hash = String(location.hash || '').replace(/^#\/?/, '');
    return ROUTES.indexOf(hash) !== -1 ? hash : 'overview';
  }

  function cssEsc(value) {
    const text = String(value === null || value === undefined ? '' : value);
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(text);
    return text.replace(/["\\]/g, '\\$&');
  }

  function focusSel(key) {
    return '[data-focus="' + cssEsc(key) + '"]';
  }

  function errorText(error) {
    if (error && typeof error.message === 'string' && error.message.trim()) return error.message.trim();
    if (typeof error === 'string' && error.trim()) return error.trim();
    return '操作没有完成，请稍后重试。';
  }

  function nowClock() {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function hideVizTip() {
    const tip = document.getElementById('viz-tip');
    if (tip) tip.hidden = true;
  }

  function showToast(message) {
    const text = typeof message === 'string' ? message.trim() : '';
    if (!text || !el.toastRegion) return;
    el.toastRegion.textContent = text;
    el.toastRegion.classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.toastRegion.classList.remove('is-visible'); }, 4200);
  }

  function pendingServiceLabel(pending) {
    if (!pending || typeof pending.kind !== 'string' || pending.kind.indexOf('service-') !== 0) return '';
    const map = {
      'service-install': '正在更新或安装后台服务',
      'service-start': '正在启动服务',
      'service-stop': '正在停止服务',
      'service-restart': '正在重启服务'
    };
    return map[pending.kind] || '';
  }

  // ---------- 图表提示浮层 ----------

  const vizTip = document.createElement('div');
  vizTip.className = 'viz-tip';
  vizTip.id = 'viz-tip';
  vizTip.setAttribute('aria-hidden', 'true');
  vizTip.hidden = true;
  document.body.appendChild(vizTip);

  function showVizTip(target, x, y) {
    vizTip.textContent = target.getAttribute('data-tip') || '';
    vizTip.hidden = false;
    const pad = 12;
    const rect = vizTip.getBoundingClientRect();
    let left = Math.min(x + 14, window.innerWidth - rect.width - pad);
    left = Math.max(pad, left);
    let top = y + 16;
    if (top + rect.height > window.innerHeight - pad) top = y - rect.height - 12;
    vizTip.style.left = left + 'px';
    vizTip.style.top = Math.max(pad, top) + 'px';
  }

  el.view.addEventListener('pointerover', function (e) {
    const target = e.target instanceof Element ? e.target.closest('[data-tip]') : null;
    if (target) showVizTip(target, e.clientX, e.clientY);
  });
  el.view.addEventListener('pointermove', function (e) {
    if (vizTip.hidden) return;
    const target = e.target instanceof Element ? e.target.closest('[data-tip]') : null;
    if (target) showVizTip(target, e.clientX, e.clientY);
    else hideVizTip();
  });
  el.view.addEventListener('pointerout', function (e) {
    const target = e.target instanceof Element ? e.target.closest('[data-tip]') : null;
    if (target) hideVizTip();
  });
  el.view.addEventListener('focusin', function (e) {
    const target = e.target instanceof Element ? e.target.closest('[data-tip]') : null;
    if (target) {
      const rect = target.getBoundingClientRect();
      showVizTip(target, rect.left + 24, rect.bottom - 6);
    }
  });
  el.view.addEventListener('focusout', function (e) {
    const target = e.target instanceof Element ? e.target.closest('[data-tip]') : null;
    if (target) hideVizTip();
  });
  window.addEventListener('scroll', hideVizTip, true);

  // ---------- 对话框 ----------

  function openModal(config) {
    if (state.modalOpen) return Promise.resolve(false);
    return new Promise(function (resolve) {
      const trigger = document.activeElement;
      const triggerKey = trigger && trigger.getAttribute ? trigger.getAttribute('data-focus') : null;
      state.modalOpen = true;
      const checkHtml = config.checkLabel
        ? '<label class="modal-check" for="modal-consent"><input type="checkbox" id="modal-consent" data-focus="modal-consent">' +
          '<span>' + ui.esc(config.checkLabel) + '</span></label>' +
          '<p class="modal-helper" id="modal-helper">勾选后才能确认。</p>'
        : '';
      el.modalRoot.innerHTML =
        '<div class="modal-backdrop" data-modal-backdrop>' +
        '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title" aria-describedby="modal-desc" tabindex="-1">' +
        '<div class="modal-head"><h2 id="modal-title">' + ui.esc(config.title) + '</h2>' +
        '<button type="button" class="icon-btn" data-modal-cancel aria-label="关闭对话框">' + ui.icon('x', 'icon icon-sm') + '</button></div>' +
        '<div class="modal-body" id="modal-desc">' +
        (config.intro ? '<p class="modal-intro">' + ui.esc(config.intro) + '</p>' : '') +
        (config.bullets && config.bullets.length
          ? '<ul class="modal-list">' + config.bullets.map(function (b) { return '<li>' + ui.esc(b) + '</li>'; }).join('') + '</ul>'
          : '') +
        checkHtml + '</div>' +
        '<div class="modal-actions">' +
        (config.singleAction ? '' : '<button type="button" class="btn modal-cancel-btn" data-modal-cancel data-focus="modal-cancel">' +
          ui.esc(config.cancelLabel || '取消') + '</button>') +
        '<button type="button" class="btn ' + (config.tone === 'danger' ? 'btn-danger' : 'btn-primary') + '" data-modal-confirm data-focus="modal-confirm"' +
        (config.checkLabel ? ' disabled' : '') + '>' + ui.esc(config.confirmLabel || '确认') + '</button>' +
        '</div></div></div>';

      const modalEl = el.modalRoot.querySelector('.modal');
      const backdrop = el.modalRoot.querySelector('[data-modal-backdrop]');
      const confirmBtn = el.modalRoot.querySelector('[data-modal-confirm]');
      const cancelBtn = el.modalRoot.querySelector('.modal-cancel-btn');
      const checkbox = el.modalRoot.querySelector('#modal-consent');
      const inertTargets = [el.appShell, document.querySelector('.skip-link')].filter(Boolean);
      inertTargets.forEach(function (node) { node.inert = true; });
      document.body.classList.add('modal-open');

      if (checkbox) {
        checkbox.addEventListener('change', function () {
          confirmBtn.disabled = !checkbox.checked;
        });
      }

      function close(result) {
        document.removeEventListener('keydown', onKeydown, true);
        el.modalRoot.innerHTML = '';
        inertTargets.forEach(function (node) { node.inert = false; });
        document.body.classList.remove('modal-open');
        state.modalOpen = false;

        const restoreSelector = config.fallbackFocus || (triggerKey ? focusSel(triggerKey) : null);
        if (state.needsRender) {
          state.needsRender = false;
          state.pendingFocus = restoreSelector;
          renderAll({ force: true });
        } else if (trigger && trigger.isConnected && !trigger.disabled) {
          try { trigger.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
        } else if (restoreSelector) {
          const fallback = document.querySelector(restoreSelector);
          if (fallback && !fallback.disabled) {
            try { fallback.focus({ preventScroll: true }); } catch (err2) { /* ignore */ }
          }
        }
        resolve(result);
      }

      el.modalRoot.querySelectorAll('[data-modal-cancel]').forEach(function (node) {
        node.addEventListener('click', function () { close(false); });
      });
      confirmBtn.addEventListener('click', function () {
        if (!confirmBtn.disabled) close(true);
      });
      backdrop.addEventListener('mousedown', function (e) {
        if (e.target === backdrop) close(false);
      });

      function onKeydown(e) {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          close(false);
          return;
        }
        if (e.key !== 'Tab') return;
        const focusables = Array.from(modalEl.querySelectorAll(
          'button:not([disabled]), input:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'
        )).filter(function (node) { return node.getClientRects().length > 0; });
        if (!focusables.length) {
          e.preventDefault();
          modalEl.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === modalEl)) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }

      document.addEventListener('keydown', onKeydown, true);

      if (config.focus === 'checkbox' && checkbox) checkbox.focus();
      else if ((config.focus === 'confirm' || config.singleAction) && !confirmBtn.disabled) confirmBtn.focus();
      else if (cancelBtn) cancelBtn.focus();
      else modalEl.focus();
    });
  }

  // ---------- 视图上下文与渲染 ----------

  function viewCtx() {
    return {
      snap: state.snap,
      pending: state.pending,
      logs: state.logs,
      logsLoading: state.logsLoading,
      logsError: state.logsError,
      logsUpdatedAt: state.logsUpdatedAt,
      logTab: state.logTab,
      diagRunning: state.diagRunning,
      diagResult: state.diagResult,
      integrationErrors: state.integrationErrors,
      pairing: state.pairing,
      pairExpired: state.pairExpired,
      pollDraft: state.pollDraft,
      pollError: state.pollError,
      highlightIntegration: state.highlightIntegration
    };
  }

  function setFlag(id, spec) {
    const node = document.getElementById(id);
    if (!node) return;
    if (!spec) {
      node.hidden = true;
      node.className = 'nav-flag';
      node.textContent = '';
      node.removeAttribute('title');
      node.removeAttribute('aria-label');
      return;
    }
    node.hidden = false;
    node.title = spec.title;
    node.setAttribute('aria-label', spec.title);
    if (spec.dot) {
      node.className = 'nav-flag dot ' + spec.cls;
      node.textContent = '';
    } else {
      node.className = 'nav-flag count ' + spec.cls;
      node.textContent = spec.text;
    }
  }

  function renderChrome(snap) {
    if (!el.sideStatus) return;
    const pendingLabel = pendingServiceLabel(state.pending);
    let label = '正在读取服务状态…';
    let tone = 'neutral';
    let meta = '';
    if (snap) {
      const svc = ui.servicePresentation(snap);
      label = svc.label;
      tone = svc.tone;
      if (pendingLabel) { label = pendingLabel; tone = 'busy'; }
      const server = snap.server && typeof snap.server === 'object' ? snap.server : null;
      if (snap.service === 'online' && server) {
        meta = (ui.str(server.version) ? 'v' + ui.str(server.version) : '') +
          (Number.isFinite(Number(server.port)) ? ' · 端口 ' + Number(server.port) : '');
      } else if (snap.service === 'stopped') meta = '可在维护中启动';
      else if (snap.service === 'missing') meta = '可在维护中安装';
      else if (snap.service === 'unavailable') meta = '请检查服务状态';
    } else if (state.snapError) {
      label = '无法读取服务状态';
      tone = 'danger';
    }
    const mark = tone === 'busy'
      ? '<span class="spinner xs light" aria-hidden="true"></span>'
      : '<span class="status-dot ' + ui.esc(tone) + '" aria-hidden="true"></span>';
    el.sideStatus.innerHTML = mark +
      '<div class="side-status-text"><span class="side-status-label">' + ui.esc(label) + '</span>' +
      (meta ? '<span class="side-status-meta">' + ui.esc(meta) + '</span>' : '') + '</div>';

    const onlineCompatible = !!(snap && snap.service === 'online' && snap.compatible === true);
    const integrations = snap && Array.isArray(snap.integrations) ? snap.integrations : [];
    const voice = snap && snap.voice && typeof snap.voice === 'object' ? snap.voice : null;
    const devices = voice && Array.isArray(voice.devices) ? voice.devices : null;

    let intFlag = null;
    if (onlineCompatible) {
      const faults = integrations.filter(function (item) { return ui.integrationStatus(item).kind === 'fault'; }).length;
      if (faults) intFlag = { text: String(faults), cls: 'warn', title: faults + ' 项集成需要处理' };
    }
    setFlag('nav-flag-integrations', intFlag);

    setFlag('nav-flag-phone', onlineCompatible && devices && devices.length === 0
      ? { dot: true, cls: 'warn', title: '没有已授权设备' } : null);

    let voiceFlag = null;
    if (onlineCompatible && voice) {
      if (ui.str(voice.installError)) voiceFlag = { dot: true, cls: 'danger', title: '语音模型安装失败' };
      else if (voice.installing === true) voiceFlag = { dot: true, cls: 'warn', title: '正在安装本机语音模型' };
      else if (voice.provider === 'qwen' && voice.installed !== true) voiceFlag = { dot: true, cls: 'warn', title: '本机语音模型尚未安装' };
    }
    setFlag('nav-flag-voice', voiceFlag);

    let relFlag = null;
    if (snap) {
      const rel = snap.release && typeof snap.release === 'object' ? snap.release : null;
      const relState = rel ? ui.str(rel.state) : '';
      if (snap.service === 'stopped' || snap.service === 'unavailable') relFlag = { dot: true, cls: 'danger', title: '服务未运行' };
      else if (snap.service === 'missing') relFlag = { dot: true, cls: 'warn', title: '后台服务未安装' };
      else if (relState === 'blocked') relFlag = { dot: true, cls: 'danger', title: '更新受阻' };
      else if (relState === 'upgrade' || (snap.service === 'online' && snap.compatible !== true)) relFlag = { dot: true, cls: 'warn', title: '后台服务需要更新' };
    }
    setFlag('nav-flag-maintenance', relFlag);
    setFlag('nav-flag-overview', null);
    setFlag('nav-flag-board', null);
    setFlag('nav-flag-settings', null);
  }

  function bannerNotice(tone, iconName, title, text, extra) {
    return '<div class="notice ' + tone + '"' + (tone === 'danger' ? ' role="alert"' : '') + '>' +
      ui.icon(iconName, 'icon icon-sm') +
      '<div class="notice-text">' + (title ? '<strong>' + ui.esc(title) + '</strong>' : '') +
      '<span>' + ui.esc(text) + '</span></div>' + (extra || '') + '</div>';
  }

  function renderBanner(snap) {
    if (!el.banner) return;
    const items = [];
    if (state.snapError && (snap || state.route === 'board')) {
      items.push(bannerNotice('warn', 'alert-triangle', '状态刷新失败', state.snapError,
        '<button type="button" class="btn btn-sm" data-action="refresh-snapshot" data-focus="banner-retry">重试</button>'));
    }
    if (snap && snap.service === 'online' && snap.compatible !== true && state.route !== 'maintenance') {
      const b = ui.updateBanner(snap);
      if (b) {
        const rel = snap.release && typeof snap.release === 'object' ? snap.release : {};
        const canUpdate = b.action === 'update' && rel.state !== 'blocked' && rel.state !== 'unavailable';
        const extra = canUpdate
          ? '<button type="button" class="btn btn-sm ' + (b.tone === 'danger' ? 'btn-danger-outline' : 'btn-primary') + '" data-action="install-service" data-focus="banner-update">' +
            ui.esc(b.button) + '</button>'
          : '';
        items.push(bannerNotice(b.tone, b.tone === 'danger' ? 'alert-triangle' : 'download', b.title, b.text, extra));
      }
    }
    if (snap && ui.str(snap.note)) {
      items.push(bannerNotice('info', 'info', '', ui.str(snap.note), ''));
    }
    el.banner.innerHTML = items.length ? '<div class="update-banner-stack">' + items.join('') + '</div>' : '';
    el.banner.hidden = items.length === 0;
  }

  function updateLiveFields() {
    const snap = state.snap;
    if (!snap || !snap.server) return;
    const uptime = snap.server.uptimeSec;
    if (typeof uptime === 'number' && Number.isFinite(uptime)) {
      const text = '已运行 ' + ui.fmtUptime(uptime);
      document.querySelectorAll('[data-live="uptime"]').forEach(function (node) { node.textContent = text; });
    }
    const age = ui.fmtPhoneAge(snap.server.phoneAge);
    document.querySelectorAll('[data-live="phoneAge"]').forEach(function (node) { node.textContent = age; });
  }

  function captureFocus() {
    const active = document.activeElement;
    if (!active || !el.view.contains(active)) return null;
    const key = active.getAttribute('data-focus');
    if (!key) return null;
    let selStart = null;
    let selEnd = null;
    if (active.tagName === 'INPUT' && typeof active.selectionStart === 'number') {
      try { selStart = active.selectionStart; selEnd = active.selectionEnd; } catch (err) { /* ignore */ }
    }
    return { key: key, selStart: selStart, selEnd: selEnd };
  }

  function restoreFocus(info, pendingSelector) {
    let target = null;
    if (pendingSelector) {
      try { target = document.querySelector(pendingSelector); } catch (err) { target = null; }
    }
    if (!target && info) target = el.view.querySelector(focusSel(info.key));
    if (!target || target.disabled || target.hidden || !target.getClientRects().length) return;
    try { target.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    if (info && info.selStart !== null && target.tagName === 'INPUT' && typeof target.setSelectionRange === 'function') {
      try { target.setSelectionRange(info.selStart, info.selEnd); } catch (err2) { /* ignore */ }
    }
  }

  function focusViewTitle() {
    const h1 = el.view.querySelector('h1');
    if (h1) {
      try { h1.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    } else {
      try { el.main.focus({ preventScroll: true }); } catch (err2) { /* ignore */ }
    }
  }

  function scheduleHighlightClear() {
    setTimeout(function () {
      el.view.querySelectorAll('[data-highlight="1"]').forEach(function (node) { node.removeAttribute('data-highlight'); });
    }, 1800);
  }

  function afterRouteRender() {
    if (state.route === 'board') {
      el.main.scrollTop = 0;
      try { el.boardStage.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
      return;
    }
    el.main.scrollTop = 0;
    if (state.highlightIntegration) {
      const id = state.highlightIntegration;
      state.highlightIntegration = null;
      const row = document.getElementById('integration-row-' + id);
      if (row) {
        try { row.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
        try { row.scrollIntoView({ block: 'center' }); } catch (err2) { /* ignore */ }
        scheduleHighlightClear();
        return;
      }
    }
    focusViewTitle();
  }

  function renderAll(opts) {
    opts = opts || {};
    const snap = state.snap;
    renderChrome(snap);
    renderBanner(snap);
    const isBoard = state.route === 'board';
    el.main.classList.toggle('is-board', isBoard);
    el.boardStage.hidden = !isBoard;
    el.view.hidden = isBoard;

    document.querySelectorAll('.nav-item').forEach(function (link) {
      if (link.getAttribute('data-route') === state.route) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });

    if (isBoard) {
      if (opts.routeChange) focusBoardStage();
      if (opts.boardUpdate !== false) sendBoardUpdate();
      return;
    }

    if (state.modalOpen && !opts.force) {
      state.needsRender = true;
      return;
    }

    const prevScroll = el.main.scrollTop;
    const focusInfo = captureFocus();
    const pendingSel = opts.pendingFocus || state.pendingFocus;
    state.pendingFocus = null;
    let html;
    if (!snap) {
      if (state.snapError) {
        html = '<div class="fatal-state" role="alert"><strong>无法读取服务状态</strong><p>' + ui.esc(state.snapError) + '</p>' +
          '<button type="button" class="btn btn-sm btn-secondary" data-action="refresh-snapshot" data-focus="retry-snapshot">重试</button></div>';
      } else {
        html = '<div class="loading-state" role="status"><span class="spinner" aria-hidden="true"></span><span>正在读取服务状态…</span></div>';
      }
    } else {
      html = views.render(state.route, viewCtx());
    }
    el.view.innerHTML = html;
    if (opts.routeChange) {
      afterRouteRender();
    } else {
      restoreFocus(focusInfo, pendingSel);
      el.main.scrollTop = prevScroll;
      if (snap) updateLiveFields();
    }
  }

  function focusBoardStage() {
    el.main.scrollTop = 0;
    try { el.boardStage.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
  }

  // ---------- 快照与自动刷新 ----------

  function snapSignature(snap) {
    if (!snap) return '';
    let clone;
    try { clone = JSON.parse(JSON.stringify(snap)); } catch (err) { return ''; }
    if (clone && clone.server && typeof clone.server === 'object') {
      delete clone.server.uptimeSec;
      delete clone.server.phoneAge;
    }
    if (clone && clone.server && typeof clone.server === 'object') {
      delete clone.server.startedAt;
    }
    return JSON.stringify(clone);
  }

  function handleSnapshotError(error) {
    state.loading = false;
    state.snapError = errorText(error);
    renderAll();
  }

  function applySnapshot(result, opts) {
    opts = opts || {};
    if (!result || typeof result !== 'object' || Array.isArray(result)) {
      handleSnapshotError(new Error('服务状态格式无效。'));
      return;
    }
    const prevSnap = state.snap;
    const prevSig = snapSignature(prevSnap);
    const nextSig = snapSignature(result);
    const hadError = !!state.snapError;
    const serviceBefore = prevSnap ? prevSnap.service : null;
    const prevVoice = prevSnap && prevSnap.voice && typeof prevSnap.voice === 'object' ? prevSnap.voice : null;

    state.snap = result;
    state.snapError = '';
    state.loading = false;

    // 服务离线时，本页持有的配对码立即失效。
    if (state.pairing && result.service !== 'online') {
      clearPairingLocal(false);
    }

    // 配对窗口在别处结束（手机已配对、超时或其他入口关闭）时清除本地配对码。
    if (state.pairing && result.voice && typeof result.voice === 'object') {
      if (result.voice.pairing === true) state.pairing.seenActive = true;
      else if (state.pairing.seenActive) {
        clearPairingLocal(false);
        showToast('配对窗口已结束。');
        renderAll({ force: true });
        if (state.route === 'board' && serviceBefore !== result.service) sendBoardUpdate();
        return;
      }
    }

    // 集成恢复就绪后清除旧的失败提示。
    if (Array.isArray(result.integrations)) {
      Object.keys(state.integrationErrors).forEach(function (id) {
        const item = result.integrations.find(function (x) { return x && x.id === id; });
        if (!item || item.state === 'ready' || !ui.str(item.action)) delete state.integrationErrors[id];
      });
    }

    // 本机模型安装完成或失败时给一次提示。
    const nextVoice = result.voice && typeof result.voice === 'object' ? result.voice : null;
    if (prevVoice && prevVoice.installing === true && nextVoice && nextVoice.installing !== true) {
      if (nextVoice.installed === true) showToast('本机语音模型已安装。');
      else if (ui.str(nextVoice.installError)) showToast('本机语音模型安装失败。');
    }

    const changed = !prevSnap || nextSig !== prevSig || hadError;
    if (changed || opts.force) {
      renderAll(opts);
    } else {
      renderChrome(state.snap);
      renderBanner(state.snap);
      updateLiveFields();
    }
    if (state.route === 'board' && serviceBefore !== result.service) sendBoardUpdate();
  }

  async function refreshSnapshot(opts) {
    opts = opts || {};
    if (snapshotBusy && !opts.force) return;
    const seq = ++snapSeq;
    snapshotBusy = true;
    try {
      const result = await bridge.snapshot();
      if (seq !== snapSeq || seq < minSnapSeq) return;
      if (state.pending && !opts.afterMutation) return;
      applySnapshot(result, opts);
    } catch (error) {
      if (seq !== snapSeq || seq < minSnapSeq) return;
      if (state.pending && !opts.afterMutation) return;
      handleSnapshotError(error);
    } finally {
      if (seq === snapSeq) snapshotBusy = false;
    }
  }

  // ---------- 看板 iframe ----------

  function postToBoard(message) {
    try {
      const frame = el.boardFrame;
      if (frame && frame.contentWindow) frame.contentWindow.postMessage(message, '*');
    } catch (err) { /* ignore */ }
  }

  function offlineBoardMessage(snap) {
    if (!snap) return '暂时无法读取看板数据。';
    if (snap.service === 'stopped') return '后台服务已停止，启动后才能查看看板。';
    if (snap.service === 'missing') return '后台服务未安装，安装并启动后才能查看看板。';
    if (snap.service === 'unavailable') return '后台服务不可用，暂时无法读取看板数据。';
    return '后台服务当前离线，暂时无法读取看板数据。';
  }

  async function sendBoardUpdate() {
    if (state.route !== 'board') return;
    if (boardBusy) { boardQueued = true; return; }
    const snap = state.snap;
    if (snap && snap.service && snap.service !== 'online') {
      postToBoard({ type: 'connection', online: false, message: offlineBoardMessage(snap) });
      return;
    }
    boardBusy = true;
    try {
      const result = await bridge.board();
      if (state.route !== 'board') return;
      if (state.snap && state.snap.service !== 'online') {
        postToBoard({ type: 'connection', online: false, message: offlineBoardMessage(state.snap) });
        return;
      }
      if (result && typeof result === 'object' && !Array.isArray(result) && result.online === false) {
        postToBoard({ type: 'connection', online: false, message: ui.str(result.message, '暂时无法读取看板数据。') });
        return;
      }
      if (result && typeof result === 'object' && !Array.isArray(result) && typeof result.service === 'string' && result.service !== 'online') {
        postToBoard({ type: 'connection', online: false, message: offlineBoardMessage(result) });
        return;
      }
      const rows = Array.isArray(result) ? result : (result && Array.isArray(result.rows) ? result.rows : null);
      if (!rows) throw new Error('看板数据格式无效。');
      postToBoard({ type: 'snapshot', rows: rows });
    } catch (error) {
      postToBoard({ type: 'connection', online: false, message: errorText(error) });
    } finally {
      boardBusy = false;
      if (boardQueued) {
        boardQueued = false;
        if (state.route === 'board') sendBoardUpdate();
      }
    }
  }

  window.addEventListener('message', function (event) {
    const frame = el.boardFrame;
    if (!frame || event.source !== frame.contentWindow) return;
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    if (data.type === 'boardReady') {
      if (state.route === 'board') sendBoardUpdate();
    } else if (data.type === 'boardSettings') {
      navigate('settings');
    }
  });

  // ---------- 配对计时与清理 ----------

  function stopPairTimer() {
    if (pairTimer) { clearInterval(pairTimer); pairTimer = null; }
  }

  function startPairTimer() {
    stopPairTimer();
    pairTimer = setInterval(updatePairCountdown, 500);
  }

  function clearPairingLocal(expired) {
    state.pairing = null;
    state.pairExpired = !!expired;
    stopPairTimer();
  }

  function updatePairCountdown() {
    if (!state.pairing) { stopPairTimer(); return; }
    const info = ui.pairingState(state.pairing.expires, Date.now());
    if (info.expired) {
      // 超时后立即丢弃配对码并关闭宿主配对窗口。
      clearPairingLocal(true);
      if (state.route === 'phone') renderAll({ force: true, pendingFocus: focusSel('pair-generate') });
      else renderAll({ force: true });
      let pending;
      try { pending = bridge.cancelPair(); } catch (err) { pending = Promise.reject(err); }
      Promise.resolve(pending).then(function (res) { applyVoiceResult(res); }).catch(function () { }).finally(function () {
        refreshSnapshot({ force: true, afterMutation: true });
      });
      return;
    }
    const node = document.getElementById('pair-expiry-value');
    if (node) node.textContent = info.text;
  }

  function cancelPairOnLeave() {
    if (!state.pairing) return;
    clearPairingLocal(false);
    let pending;
    try { pending = bridge.cancelPair(); } catch (err) { pending = Promise.reject(err); }
    Promise.resolve(pending).then(function (res) { applyVoiceResult(res); }).catch(function () { }).finally(function () {
      refreshSnapshot({ force: true, afterMutation: true });
    });
  }

  function flushPairingOnUnload() {
    if (!state.pairing) return;
    clearPairingLocal(false);
    try {
      const pending = bridge.cancelPair();
      if (pending && typeof pending.catch === 'function') pending.catch(function () { });
    } catch (err) { /* ignore */ }
  }

  window.addEventListener('pagehide', flushPairingOnUnload);
  window.addEventListener('beforeunload', flushPairingOnUnload);

  function applyVoiceResult(result) {
    if (!state.snap || !result || typeof result !== 'object') return;
    if (result.voice && typeof result.voice === 'object') {
      state.snap.voice = result.voice;
      return;
    }
    const keys = ['provider', 'installed', 'devices', 'installing', 'installError', 'pairing', 'fingerprint'];
    if (keys.some(function (key) { return Object.prototype.hasOwnProperty.call(result, key); })) {
      state.snap.voice = result;
    }
  }

  // ---------- 动作：集成 ----------

  function fallbackKey(kind) {
    if (state.route === 'maintenance') return kind === 'install' ? 'release-title' : 'control-title';
    if (state.route === 'overview') return 'hero-title';
    return 'view-title';
  }

  function integrationConfirmConfig(item, actionLabel) {
    const name = ui.str(item.name, ui.SHORT_NAMES[item.id] || item.id);
    const detail = ui.str(item.detail);
    return {
      title: actionLabel + '「' + name + '」？',
      intro: detail || '将只处理这一个集成。',
      bullets: [
        '只影响 ' + name + '，不会改动其他集成、通知设置或已授权手机。',
        '会写入当前用户目录，完成后由宿主重新加载；已打开的会话可能短暂不可见。',
        '完成后会自动刷新集成状态。'
      ],
      confirmLabel: actionLabel,
      fallbackFocus: focusSel('integration-' + item.id)
    };
  }

  async function runIntegrationAction(id, actionLabel) {
    if (state.pending) return;
    state.pending = { kind: 'integration', id: id };
    delete state.integrationErrors[id];
    state.diagResult = null;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('integration-' + id) });
    let toastText = '';
    try {
      const res = await bridge.integration(id);
      toastText = res && typeof res.message === 'string' && res.message.trim()
        ? res.message.trim()
        : (actionLabel + '已完成。');
    } catch (error) {
      const message = errorText(error);
      state.integrationErrors[id] = message;
      toastText = message;
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('integration-' + id) });
    showToast(toastText);
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function handleIntegrationClick(id, isRetry) {
    if (state.pending) return;
    const snap = state.snap;
    if (!snap || !ui.canMutate(snap)) return;
    if (WRITABLE_INTEGRATIONS.indexOf(id) === -1) return;
    if (snap.voice && snap.voice.installing) return;
    const integrations = Array.isArray(snap.integrations) ? snap.integrations : [];
    const item = integrations.find(function (entry) { return entry && entry.id === id; });
    if (!item || !ui.str(item.action)) return;
    if (!isRetry) {
      const ok = await openModal(integrationConfirmConfig(item, ui.str(item.action)));
      if (!ok) return;
    }
    if (state.pending) return;
    const fresh = state.snap;
    if (!fresh || !ui.canMutate(fresh)) return;
    if (fresh.voice && fresh.voice.installing) return;
    const freshList = Array.isArray(fresh.integrations) ? fresh.integrations : [];
    const freshItem = freshList.find(function (entry) { return entry && entry.id === id; });
    if (!freshItem || !ui.str(freshItem.action)) return;
    await runIntegrationAction(id, ui.str(freshItem.action));
  }

  // ---------- 动作：语音识别 ----------

  function restoreProviderSelection(provider) {
    state.pendingFocus = focusSel('provider-radio-' + provider);
    renderAll({ force: true });
  }

  async function installModelFlow() {
    if (state.pending) return;
    state.pending = { kind: 'voice-install' };
    state.diagResult = null;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('voice-model-title') });
    let errMsg = '';
    try {
      const res = await bridge.installModel();
      applyVoiceResult(res);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('voice-model-title') });
    if (errMsg) {
      showToast(errMsg);
    } else {
      const voice = state.snap && state.snap.voice;
      if (voice && voice.installed === true && voice.installing !== true) showToast('本机语音模型已安装。');
      else if (voice && voice.installing === true) showToast('已开始下载并安装本机模型。');
      else showToast('安装请求已提交。');
    }
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function handleInstallModelClick() {
    if (state.pending) return;
    const snap = state.snap;
    if (!snap || !ui.canMutate(snap) || !snap.voice || snap.voice.installing === true) return;
    const retry = !!ui.str(snap.voice.installError);
    const ok = await openModal({
      title: retry ? '重试安装本机语音模型？' : '安装本机语音模型？',
      intro: '将下载 Qwen3-ASR 1.7B 及依赖，共约 2.5 GB。',
      bullets: [
        '需要 Apple Silicon；下载时间取决于网络。',
        '安装期间请保持 Mac 在线，不要退出墨雀。',
        '安装完成前，本机识别不可用。'
      ],
      confirmLabel: retry ? '重试安装' : '开始安装',
      fallbackFocus: focusSel('voice-model-title')
    });
    if (!ok) return;
    if (state.pending) return;
    if (!state.snap || !ui.canMutate(state.snap) || !state.snap.voice || state.snap.voice.installing === true) return;
    await installModelFlow();
  }

  async function switchProvider(provider) {
    if (state.pending) return;
    state.pending = { kind: 'provider' };
    state.diagResult = null;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('provider-title') });
    let errMsg = '';
    try {
      const res = await bridge.provider(provider);
      applyVoiceResult(res);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    if (errMsg) {
      const current = state.snap && state.snap.voice ? state.snap.voice.provider : 'qwen';
      renderAll({ force: true, pendingFocus: focusSel('provider-radio-' + current) });
      showToast(errMsg);
    } else {
      renderAll({ force: true, pendingFocus: focusSel('provider-title') });
      showToast(provider === 'deepseek' ? '已选择 DeepSeek 云端识别。' : '已选择 Qwen3-ASR 本机识别。');
    }
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function selectQwenAndInstall(prevProvider) {
    if (state.pending) return;
    state.pending = { kind: 'provider' };
    state.diagResult = null;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('provider-title') });
    let errMsg = '';
    let providerSet = false;
    try {
      const first = await bridge.provider('qwen');
      applyVoiceResult(first);
      providerSet = true;
      state.pending = { kind: 'voice-install' };
      renderAll({ force: true, pendingFocus: focusSel('voice-model-title') });
      const second = await bridge.installModel();
      applyVoiceResult(second);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    if (errMsg) {
      const current = state.snap && state.snap.voice ? state.snap.voice.provider : prevProvider;
      renderAll({ force: true, pendingFocus: focusSel(providerSet ? 'voice-model-title' : 'provider-radio-' + current) });
      showToast(errMsg);
    } else {
      renderAll({ force: true, pendingFocus: focusSel('voice-model-title') });
      const voice = state.snap && state.snap.voice;
      showToast(voice && voice.installed === true ? '已切换为本机识别。' : '已选择本机识别并开始安装模型。');
    }
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function handleProviderChange(provider) {
    const snap = state.snap;
    const current = snap && snap.voice ? snap.voice.provider : 'qwen';
    if (provider !== 'qwen' && provider !== 'deepseek') { restoreProviderSelection(current); return; }
    if (!snap || !ui.canMutate(snap) || !snap.voice || state.pending || snap.voice.installing === true || snap.voice.provider === provider) {
      restoreProviderSelection(current);
      return;
    }
    if (provider === 'deepseek') {
      const ok = await openModal({
        title: '选择 DeepSeek 云端识别？',
        intro: '选择后，语音回复的转写会按以下方式处理：',
        bullets: [
          '录音会从这台 Mac 上传到 DeepSeek 云端服务进行转写。',
          '按录音时长计费，费用由你的 DeepSeek 账户承担。',
          '需要 Mac 上已配置 DeepSeek 密钥；手机端首次使用时还会再次请求确认。'
        ],
        checkLabel: '我了解录音会上传至云端并按时长计费',
        confirmLabel: '同意并选择',
        cancelLabel: '保持当前方式',
        focus: 'checkbox',
        fallbackFocus: focusSel('provider-radio-' + current)
      });
      if (!ok) { restoreProviderSelection(current); return; }
      if (state.pending) return;
      await switchProvider('deepseek');
      return;
    }
    if (snap.voice.installed !== true) {
      const ok = await openModal({
        title: '安装并使用 Qwen3-ASR 本机识别？',
        intro: '将下载 Qwen3-ASR 1.7B 及依赖，共约 2.5 GB。',
        bullets: [
          '需要 Apple Silicon；下载时间取决于网络。',
          '安装期间请保持 Mac 在线，不要退出墨雀。',
          '安装完成后自动切换回本机识别。'
        ],
        confirmLabel: '安装并使用',
        fallbackFocus: focusSel('provider-radio-' + current)
      });
      if (!ok) { restoreProviderSelection(current); return; }
      if (state.pending) return;
      await selectQwenAndInstall(current);
      return;
    }
    await switchProvider('qwen');
  }

  // ---------- 动作：手机与配对 ----------

  async function handlePairClick() {
    if (state.pending) return;
    const snap = state.snap;
    if (!snap || !ui.canMutate(snap) || !snap.voice) return;
    if (snap.voice.pairing === true || snap.voice.installing === true) return;
    state.pending = { kind: 'pair' };
    state.pairExpired = false;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('pair-generate') });
    let res = null;
    let errMsg = '';
    try {
      res = await bridge.pair();
    } catch (error) {
      errMsg = errorText(error);
    }
    if (!errMsg) {
      if (!res || typeof res !== 'object' || typeof res.code !== 'string' || !res.code.trim()) {
        errMsg = '配对码读取失败，请重新生成。';
      } else {
        const expires = Number(res.expires);
        if (!Number.isFinite(expires) || expires <= 0) {
          errMsg = '配对码有效期无效，请重新生成。';
        } else if (state.route !== 'phone') {
          // 发起后用户已离开页面：立即关闭宿主配对窗口，不展示或保存配对码。
          try { await bridge.cancelPair(); } catch (error) { /* ignore */ }
          state.pending = null;
          renderAll({ force: true });
          refreshSnapshot({ force: true, afterMutation: true });
          return;
        } else if (ui.pairingState(expires, Date.now()).expired) {
          state.pairExpired = true;
          state.pending = null;
          try { await bridge.cancelPair().catch(function () { }); } catch (error) { /* ignore */ }
          renderAll({ force: true, pendingFocus: focusSel('pair-generate') });
          refreshSnapshot({ force: true, afterMutation: true });
          return;
        } else {
          minSnapSeq = snapSeq + 1;
          state.pairing = {
            code: res.code,
            fingerprint: typeof res.fingerprint === 'string' ? res.fingerprint : '',
            expires: expires,
            lan: Array.isArray(res.lan) ? res.lan : (snap.server && Array.isArray(snap.server.lan) ? snap.server.lan : []),
            seenActive: false
          };
          state.pairExpired = false;
          if (state.snap && state.snap.voice) state.snap.voice.pairing = true;
          state.pending = null;
          renderAll({ force: true, pendingFocus: focusSel('pair-active-title') });
          startPairTimer();
          await refreshSnapshot({ force: true, afterMutation: true });
          return;
        }
      }
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('pair-generate') });
    if (errMsg) showToast(errMsg);
  }

  async function handlePairCancel() {
    if (state.pending) return;
    const snap = state.snap;
    const hadLocal = !!state.pairing;
    const activeRemote = !!(snap && snap.voice && snap.voice.pairing === true);
    if (!hadLocal && !activeRemote) return;
    clearPairingLocal(false);
    state.pending = { kind: 'pair-cancel' };
    hideVizTip();
    renderAll({ force: true });
    let errMsg = '';
    try {
      const res = await bridge.cancelPair();
      applyVoiceResult(res);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('pair-generate') });
    if (errMsg) showToast(errMsg);
    else if (state.route === 'phone') showToast('已取消配对。');
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function handleRevokeClick(button) {
    if (state.pending) return;
    const snap = state.snap;
    if (!snap || !ui.canMutate(snap) || !snap.voice || snap.voice.installing === true) return;
    const id = ui.str(button.getAttribute('data-id'));
    const name = ui.str(button.getAttribute('data-name'), '这台设备');
    const devices = Array.isArray(snap.voice.devices) ? snap.voice.devices : [];
    if (!id || !devices.some(function (d) { return d && d.id === id; })) return;
    const ok = await openModal({
      title: '撤销「' + name + '」的授权？',
      intro: '撤销后，这台设备会立即失去访问权限。',
      bullets: [
        '无法继续查看看板、接收通知或语音回复。',
        '需要重新配对才能再次使用墨雀。',
        '其他已授权设备不受影响。'
      ],
      confirmLabel: '撤销授权',
      cancelLabel: '保留设备',
      tone: 'danger',
      fallbackFocus: focusSel('devices-title')
    });
    if (!ok) return;
    if (state.pending) return;
    state.pending = { kind: 'revoke', id: id };
    state.diagResult = null;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('devices-title') });
    let errMsg = '';
    try {
      const res = await bridge.revoke(id);
      applyVoiceResult(res);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('devices-title') });
    showToast(errMsg || '已撤销该设备的授权。');
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  // ---------- 动作：后台服务与维护 ----------

  function installServiceConfig(snap) {
    const rel = snap.release && typeof snap.release === 'object' ? snap.release : {};
    const devices = snap.voice && Array.isArray(snap.voice.devices) ? snap.voice.devices.length : null;
    const fallbackFocus = focusSel(fallbackKey('install'));
    if (snap.service === 'online') {
      const from = ui.str(rel.version);
      const to = ui.str(rel.bundledVersion);
      if (rel.state === 'upgrade') {
        return {
          title: to ? '更新后台服务到 ' + to + '？' : '更新并重启后台服务？',
          intro: from && to ? '将把后台服务从 ' + from + ' 更新到 ' + to + '。' : '将使用墨雀随附的后台服务替换并重启当前服务。',
          bullets: [
            '后台服务会重启，手机会短暂断开。',
            devices !== null ? '已授权的 ' + devices + ' 台手机不需要重新配对。' : '已授权的手机不需要重新配对。',
            '更新后即可使用集成、语音与设备管理。'
          ],
          confirmLabel: '更新并重启',
          fallbackFocus: fallbackFocus
        };
      }
      if (snap.compatible !== true) {
        return {
          title: '更新并重启后台服务？',
          intro: to ? '将使用墨雀随附的后台服务（' + to + '）替换并重启当前服务。' : '将使用墨雀随附的后台服务替换并重启当前服务。',
          bullets: [
            '后台服务会重启，手机会短暂断开。',
            devices !== null ? '已授权的 ' + devices + ' 台手机不需要重新配对。' : '已授权的手机不需要重新配对。',
            '更新后即可使用集成、语音与设备管理。'
          ],
          confirmLabel: '更新并重启',
          fallbackFocus: fallbackFocus
        };
      }
      return {
        title: '重新安装后台服务？',
        intro: '将使用墨雀随附的后台服务重新安装并启动。',
        bullets: [
          '后台服务会重启，手机会短暂断开。',
          '完成后此页面会自动刷新服务状态。'
        ],
        confirmLabel: '重新安装',
        fallbackFocus: fallbackFocus
      };
    }
    if (snap.service === 'missing') {
      return {
        title: '安装墨雀后台服务？',
        intro: '将安装墨雀随附的后台服务并启动。',
        bullets: [
          '安装过程会按需联网下载依赖，可能需要数分钟。',
          '安装期间请保持 Mac 联网，不要退出墨雀。',
          '安装完成后服务会自动启动，手机即可配对连接。'
        ],
        confirmLabel: '安装并启动',
        fallbackFocus: fallbackFocus
      };
    }
    return {
      title: '重新安装并启动后台服务？',
      intro: '后台服务当前不可用。将使用墨雀随附的后台服务重新安装并启动。',
      bullets: [
        '安装过程会按需联网下载依赖，可能需要数分钟。',
        '安装期间请保持 Mac 联网，不要退出墨雀。',
        '完成后此页面会自动刷新服务状态。'
      ],
      confirmLabel: '安装并启动',
      fallbackFocus: fallbackFocus
    };
  }

  async function runServiceOperation(action) {
    if (state.pending) return;
    state.pending = { kind: 'service-' + action };
    state.diagResult = null;
    state.integrationErrors = {};
    hideVizTip();
    const focusKey = action === 'install' || action === 'restart' || action === 'stop' || action === 'start'
      ? (state.route === 'maintenance'
        ? (action === 'install' ? 'release-title' : 'control-title')
        : (state.route === 'overview' ? 'hero-title' : null))
      : null;
    if (state.route !== 'board') renderAll({ force: true, pendingFocus: focusKey ? focusSel(focusKey) : undefined });
    else renderAll({ force: true });
    if (action === 'stop' || action === 'restart' || action === 'install') {
      if (state.pairing) clearPairingLocal(false);
    }
    let result = null;
    let errMsg = '';
    try {
      result = await bridge[action]();
    } catch (error) {
      errMsg = errorText(error);
    }
    await refreshSnapshot({ force: true, afterMutation: true });
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusKey && state.route !== 'board' ? focusSel(focusKey) : undefined });
    let toastMsg = '';
    const expected = action === 'stop' ? 'stopped' : 'online';
    if (errMsg) toastMsg = errMsg;
    else if (result && ui.str(result.note)) toastMsg = ui.str(result.note);
    else if (!result || result.service !== expected || state.snapError || state.snap?.service !== expected) {
      toastMsg = '未确认服务状态，请刷新核对。';
    } else if (action === 'install') toastMsg = '后台服务已更新并启动。';
    else if (action === 'restart') toastMsg = '服务已重启。';
    else if (action === 'stop') toastMsg = '服务已停止。';
    else if (action === 'start') toastMsg = '服务已启动。';
    if (toastMsg) showToast(toastMsg);
    if (state.route === 'board') sendBoardUpdate();
    if (state.route === 'maintenance') loadLogs();
  }

  async function handleInstallServiceClick() {
    if (state.pending || !state.snap) return;
    const snap = state.snap;
    const rel = snap.release && typeof snap.release === 'object' ? snap.release : {};
    if (snap.service === 'online' && snap.compatible === true && rel.state !== 'upgrade') return;
    if (rel.state === 'blocked') {
      showToast(ui.str(rel.detail, '当前更新受阻。'));
      return;
    }
    if (!['current', 'upgrade'].includes(rel.state)) return;
    const ok = await openModal(installServiceConfig(snap));
    if (!ok || state.pending) return;
    const fresh = state.snap;
    if (!fresh) return;
    const freshRel = fresh.release && typeof fresh.release === 'object' ? fresh.release : {};
    if (!['current', 'upgrade'].includes(freshRel.state) || freshRel.bundledDigest !== rel.bundledDigest ||
        freshRel.digest !== rel.digest || fresh.service !== snap.service || fresh.voice?.installing) {
      showToast('服务或安装包状态已变化，请重新核对。');
      return;
    }
    await runServiceOperation('install');
  }

  async function handleRestartServiceClick() {
    if (state.pending || !state.snap) return;
    if (state.snap.service !== 'online') return;
    const snap = state.snap;
    const devices = snap.voice && Array.isArray(snap.voice.devices) ? snap.voice.devices.length : null;
    const ok = await openModal({
      title: '重启后台服务？',
      intro: '后台进程会重新启动。',
      bullets: [
        '手机会短暂断开，后台启动后自动重连。',
        '未确认的回复请先核对原会话，避免重复发送。',
        devices !== null ? '已授权的 ' + devices + ' 台手机不需要重新配对。' : '已授权的手机不需要重新配对。'
      ],
      confirmLabel: '重启服务',
      fallbackFocus: focusSel(fallbackKey('control'))
    });
    if (!ok || state.pending) return;
    if (!state.snap || state.snap.service !== 'online') return;
    await runServiceOperation('restart');
  }

  async function handleStopServiceClick() {
    if (state.pending || !state.snap) return;
    if (state.snap.service !== 'online') return;
    const ok = await openModal({
      title: '停止后台服务？',
      intro: '停止后，墨雀的手机服务和本机控制台都会离线。',
      bullets: [
        '手机会立即失去连接，通知与语音回复中断。',
        '此窗口会保留，可稍后在「维护」里启动后台服务。'
      ],
      confirmLabel: '停止服务',
      cancelLabel: '保持运行',
      tone: 'danger',
      fallbackFocus: focusSel(fallbackKey('control'))
    });
    if (!ok || state.pending) return;
    if (!state.snap || state.snap.service !== 'online') return;
    await runServiceOperation('stop');
  }

  async function handleStartServiceClick() {
    if (state.pending || !state.snap) return;
    const service = state.snap.service;
    if (service !== 'stopped' && service !== 'unavailable') return;
    await runServiceOperation('start');
  }

  // ---------- 动作：诊断、日志与设置 ----------

  function handleDiagnosticsClick() {
    if (!state.snap || state.pending) return;
    if (state.snap.voice && state.snap.voice.installing === true) return;
    hideVizTip();
    const diag = ui.diagnostics(state.snap);
    state.diagResult = { checks: diag.checks, summary: diag.summary, ranAt: Date.now() };
    renderAll({ force: true, pendingFocus: focusSel('diag-title') });
    showToast('诊断完成：' + views.diagSummaryText(diag.summary) + '。');
  }

  async function loadLogs() {
    if (state.logsLoading) return;
    state.logsLoading = true;
    state.logsError = '';
    renderAll({ force: true });
    try {
      const res = await bridge.logs();
      if (!res || typeof res !== 'object' || !Array.isArray(res.out) || !Array.isArray(res.err)) {
        throw new Error('日志数据格式无效。');
      }
      state.logs = {
        out: res.out.map(function (line) { return String(line); }),
        err: res.err.map(function (line) { return String(line); })
      };
      state.logsLoaded = true;
      state.logsUpdatedAt = nowClock();
    } catch (error) {
      state.logsError = errorText(error);
    }
    state.logsLoading = false;
    renderAll({ force: true });
  }

  function handleLogTab(tab) {
    state.logTab = tab === 'err' ? 'err' : 'out';
    renderAll({ force: true, pendingFocus: focusSel('log-tab-' + state.logTab) });
  }

  async function handleNotificationsCheck() {
    if (state.pending) return;
    state.pending = { kind: 'notifications' };
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('check-notifications') });
    let errMsg = '';
    try {
      const res = await bridge.notifications();
      if (state.snap) {
        if (!state.snap.settings || typeof state.snap.settings !== 'object') state.snap.settings = {};
        if (typeof res === 'boolean') state.snap.settings.notifications = res;
        else if (res && typeof res === 'object') {
          if (typeof res.notifications === 'boolean') state.snap.settings.notifications = res.notifications;
          else if (res.settings && typeof res.settings === 'object') {
            state.snap.settings = Object.assign({}, state.snap.settings, res.settings);
          }
          if (typeof res.login === 'boolean') state.snap.settings.login = res.login;
          if (typeof res.approvalRequired === 'boolean') state.snap.settings.approvalRequired = res.approvalRequired;
        }
      }
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('check-notifications') });
    showToast(errMsg || '已打开系统通知设置。');
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  async function handleLoginToggle(enabled) {
    if (state.pending || !state.snap) {
      renderAll({ force: true, pendingFocus: focusSel('login-toggle') });
      return;
    }
    if (!state.snap.settings || typeof state.snap.settings !== 'object') state.snap.settings = {};
    const previous = state.snap.settings.login === true;
    state.pending = { kind: 'login' };
    state.snap.settings.login = enabled;
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('login-toggle') });
    let errMsg = '';
    try {
      const res = await bridge.login(enabled);
      if (res && typeof res === 'object') {
        if (res.settings && typeof res.settings === 'object') {
          state.snap.settings = Object.assign({}, state.snap.settings, res.settings);
        } else if (typeof res.login === 'boolean') state.snap.settings.login = res.login;
        if (typeof res.approvalRequired === 'boolean') state.snap.settings.approvalRequired = res.approvalRequired;
      }
    } catch (error) {
      errMsg = errorText(error);
      state.snap.settings.login = previous;
    }
    state.pending = null;
    renderAll({ force: true, pendingFocus: focusSel('login-toggle') });
    showToast(errMsg || (enabled ? '已开启登录时自动启动。' : '已关闭登录时自动启动。'));
    await refreshSnapshot({ force: true, afterMutation: true });
    if (!errMsg && enabled && state.snap && state.snap.settings && state.snap.settings.approvalRequired === true) {
      showToast('登录项需要系统批准，请在系统设置中允许墨雀。');
    }
  }

  async function handleSavePoll() {
    if (state.pending) return;
    const input = document.getElementById('poll-input');
    const raw = String(input ? input.value : (state.pollDraft !== null ? state.pollDraft : '')).trim();
    state.pollDraft = raw;
    const invalid = !/^\d+$/.test(raw) || Number(raw) < 5 || Number(raw) > 120;
    if (invalid) {
      state.pollError = '请输入 5 到 120 之间的整数。';
      renderAll({ force: true, pendingFocus: focusSel('poll-input') });
      return;
    }
    if (!state.snap || !ui.canMutate(state.snap)) {
      state.pollError = '后台服务离线或版本较旧，暂时不能修改轮询间隔。';
      renderAll({ force: true, pendingFocus: focusSel('poll-input') });
      return;
    }
    const seconds = Number(raw);
    state.pollError = '';
    state.pending = { kind: 'poll' };
    hideVizTip();
    renderAll({ force: true, pendingFocus: focusSel('poll-input') });
    let res = null;
    let errMsg = '';
    try {
      res = await bridge.poll(seconds);
    } catch (error) {
      errMsg = errorText(error);
    }
    state.pending = null;
    if (errMsg) {
      state.pollError = errMsg;
      renderAll({ force: true, pendingFocus: focusSel('poll-input') });
      return;
    }
    const returned = res && Number.isInteger(Number(res.pollSec)) ? Number(res.pollSec) : seconds;
    if (state.snap) {
      if (!state.snap.server || typeof state.snap.server !== 'object') state.snap.server = {};
      state.snap.server.pollSec = returned;
    }
    state.pollDraft = null;
    state.pollError = '';
    renderAll({ force: true, pendingFocus: focusSel('poll-input') });
    showToast('轮询间隔已更新为 ' + returned + ' 秒。');
    await refreshSnapshot({ force: true, afterMutation: true });
  }

  // ---------- 路由与事件 ----------

  function navigate(route, integrationId) {
    if (ROUTES.indexOf(route) === -1) return;
    hideVizTip();
    if (integrationId) state.highlightIntegration = integrationId;
    const targetHash = '#' + route;
    if (location.hash === targetHash) {
      state.route = route;
      renderAll({ routeChange: true });
    } else {
      location.hash = route;
    }
  }

  function onHashChange() {
    const previous = state.route;
    const next = routeFromHash();
    // 原生「前往」与快捷键也会切页，绝不能把上一页的确认留到下一页。
    if (previous !== next && state.modalOpen) el.modalRoot.querySelector('[data-modal-cancel]')?.click();
    state.route = next;
    hideVizTip();
    if (previous === 'phone' && next !== 'phone') {
      cancelPairOnLeave();
      state.pairExpired = false;
    }
    if (next === 'maintenance') loadLogs();
    renderAll({ routeChange: true });
  }

  function handleAction(action, button) {
    switch (action) {
      case 'integration':
        handleIntegrationClick(ui.str(button.getAttribute('data-id')), button.getAttribute('data-retry') === '1');
        break;
      case 'pair':
        handlePairClick();
        break;
      case 'pair-cancel':
        handlePairCancel();
        break;
      case 'revoke':
        handleRevokeClick(button);
        break;
      case 'install-model':
        handleInstallModelClick();
        break;
      case 'install-service':
        handleInstallServiceClick();
        break;
      case 'restart-service':
        handleRestartServiceClick();
        break;
      case 'stop-service':
        handleStopServiceClick();
        break;
      case 'start-service':
        handleStartServiceClick();
        break;
      case 'run-diagnostics':
        handleDiagnosticsClick();
        break;
      case 'refresh-logs':
        loadLogs();
        break;
      case 'log-tab':
        handleLogTab(button.getAttribute('data-tab'));
        break;
      case 'refresh-snapshot':
        refreshSnapshot({ force: true });
        break;
      case 'check-notifications':
        handleNotificationsCheck();
        break;
      default:
        break;
    }
  }

  document.addEventListener('click', function (event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (el.modalRoot && el.modalRoot.contains(target)) return;
    const goto = target.closest('[data-goto]');
    if (goto) {
      event.preventDefault();
      navigate(goto.getAttribute('data-goto'), goto.getAttribute('data-goto-int') || null);
      return;
    }
    const button = target.closest('[data-action]');
    if (!button || button.disabled) return;
    handleAction(button.getAttribute('data-action'), button);
  });

  el.view.addEventListener('change', function (event) {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    if (target.name === 'voice-provider' && target.type === 'radio') {
      handleProviderChange(target.value);
    } else if (target.id === 'login-toggle') {
      handleLoginToggle(target.checked);
    }
  });

  el.view.addEventListener('input', function (event) {
    const target = event.target;
    if (target instanceof HTMLElement && target.id === 'poll-input') {
      state.pollDraft = target.value;
      if (state.pollError) {
        state.pollError = '';
        target.removeAttribute('aria-invalid');
        target.setAttribute('aria-describedby', 'poll-help');
        const errNode = document.getElementById('poll-error');
        if (errNode) { errNode.hidden = true; errNode.textContent = ''; }
      }
    }
  });

  el.view.addEventListener('submit', function (event) {
    if (event.target && event.target.id === 'poll-form') {
      event.preventDefault();
      handleSavePoll();
    }
  });

  document.querySelectorAll('.nav-item').forEach(function (link) {
    link.addEventListener('click', function (event) {
      const route = link.getAttribute('data-route');
      if (location.hash === '#' + route) {
        event.preventDefault();
        navigate(route, null);
      }
    });
  });

  const skipLink = document.querySelector('.skip-link');
  if (skipLink) {
    skipLink.addEventListener('click', function (event) {
      event.preventDefault();
      try { el.main.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    });
  }

  window.addEventListener('hashchange', onHashChange);

  function tick() {
    if (document.hidden) return;
    refreshSnapshot();
    if (state.route === 'board') sendBoardUpdate();
  }

  setInterval(tick, 5000);

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) return;
    refreshSnapshot();
    if (state.route === 'board') sendBoardUpdate();
  });

  // ---------- 启动 ----------

  state.route = routeFromHash();
  renderAll();
  refreshSnapshot();
  if (state.route === 'maintenance') loadLogs();
  if (state.route === 'board') sendBoardUpdate();
})();
