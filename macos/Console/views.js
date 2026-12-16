/*
 * 墨雀控制台 — 视图渲染（纯字符串模板，不访问原生桥，不发起网络请求）。
 * 所有动态文本都经过转义；文案与状态口径沿用已验收的设计基线。
 */
(function (global) {
  'use strict';

  const NS = global.InkFinchConsole = global.InkFinchConsole || {};
  const ui = NS.ui;
  if (!ui) throw new Error('墨雀控制台格式化模块未加载');

  const esc = ui.esc;
  const str = ui.str;
  const icon = ui.icon;

  const WRITABLE_INTEGRATIONS = ['claude', 'pi', 'omp', 'dsh', 'codex'];
  const REL_FALLBACK = {
    state: 'unavailable',
    detail: '未读取到版本信息。',
    version: '',
    buildId: '',
    bundledVersion: '',
    bundledBuildId: ''
  };

  // ---------- 通用小工具 ----------

  function pendingLabel(action) {
    const label = str(action);
    if (!label) return '处理中…';
    if (/安装/.test(label)) return '安装中…';
    if (/更新/.test(label)) return '更新中…';
    if (/修复/.test(label)) return '修复中…';
    if (/检测|检查/.test(label)) return '检测中…';
    const clean = label.replace(/[….]+$/, '');
    if (/中$/.test(clean)) return clean + '…';
    return clean + '中…';
  }

  function fmtClock(ms) {
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    const p = n => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function normalize(ctx) {
    const input = ctx || {};
    const snap = input.snap && typeof input.snap === 'object' ? input.snap : null;
    const raw = snap || {};
    const server = raw.server && typeof raw.server === 'object' ? raw.server : null;
    const release = raw.release && typeof raw.release === 'object' ? raw.release : null;
    const voice = raw.voice && typeof raw.voice === 'object' ? raw.voice : null;
    const integrations = Array.isArray(raw.integrations)
      ? raw.integrations.filter(item => item && typeof item === 'object' && typeof item.id === 'string')
      : [];
    const settings = raw.settings && typeof raw.settings === 'object' ? raw.settings : {};
    const logs = input.logs && typeof input.logs === 'object' ? input.logs : { out: [], err: [] };
    return {
      snap,
      raw,
      server,
      release,
      voice,
      integrations,
      settings,
      logs: {
        out: Array.isArray(logs.out) ? logs.out : [],
        err: Array.isArray(logs.err) ? logs.err : []
      },
      pending: input.pending && input.pending.kind ? input.pending : null,
      integrationErrors: input.integrationErrors && typeof input.integrationErrors === 'object' ? input.integrationErrors : {},
      pairing: input.pairing && input.pairing.code ? input.pairing : null,
      pairExpired: input.pairExpired === true,
      pollDraft: input.pollDraft === undefined ? null : input.pollDraft,
      pollError: str(input.pollError),
      logsLoading: input.logsLoading === true,
      logsError: str(input.logsError),
      logsUpdatedAt: str(input.logsUpdatedAt),
      highlightIntegration: str(input.highlightIntegration),
      logTab: input.logTab === 'err' ? 'err' : 'out',
      diagRunning: input.diagRunning === true,
      diagResult: input.diagResult && typeof input.diagResult === 'object' ? input.diagResult : null
    };
  }

  function relView(release) {
    if (!release) return REL_FALLBACK;
    return {
      state: str(release.state, 'unavailable'),
      detail: str(release.detail),
      version: str(release.version),
      buildId: str(release.buildId),
      bundledVersion: str(release.bundledVersion),
      bundledBuildId: str(release.bundledBuildId)
    };
  }

  function packageVerified(release) {
    return release && ['current', 'upgrade'].includes(release.state);
  }

  function isOnline(raw) {
    return raw.service === 'online';
  }

  function canMutate(raw) {
    return raw.service === 'online' && raw.compatible === true;
  }

  function isPending(ctx) {
    return !!(ctx.pending && ctx.pending.kind);
  }

  function itemName(item) {
    return str(item && item.name) || ui.SHORT_NAMES[item && item.id] || str(item && item.id, '集成');
  }

  function count(value) {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
  }

  function serviceOpLabel(pending) {
    if (!pending || typeof pending.kind !== 'string' || pending.kind.indexOf('service-') !== 0) return '';
    const map = {
      'service-install': '正在更新或安装后台服务',
      'service-start': '正在启动服务',
      'service-stop': '正在停止服务',
      'service-restart': '正在重启服务'
    };
    return map[pending.kind] || '';
  }

  function serviceOpCopy(pending) {
    if (!pending) return '';
    switch (pending.kind) {
      case 'service-install': return '正在安装并启动后台服务，完成后会自动刷新…';
      case 'service-restart': return '正在重启服务，页面会在几秒内自动恢复…';
      case 'service-start': return '正在启动服务…';
      case 'service-stop': return '正在停止服务…';
      default: return '';
    }
  }

  function notice(tone, iconName, title, text, extra) {
    return '<div class="notice ' + tone + '"' + (tone === 'danger' && !extra ? ' role="alert"' : '') + '>' +
      icon(iconName, 'icon icon-sm') +
      '<div class="notice-text">' + (title ? '<strong>' + esc(title) + '</strong>' : '') +
      '<span>' + esc(text) + '</span></div>' + (extra || '') + '</div>';
  }

  function viewHead(title, lead, extra) {
    return '<header class="view-head"><div class="view-head-text">' +
      '<h1 tabindex="-1" data-focus="view-title">' + esc(title) + '</h1>' +
      '<p class="lead">' + esc(lead) + '</p></div>' + (extra || '') + '</header>';
  }

  function panelHead(id, title, sub, extra, focusKey) {
    return '<div class="panel-head"><div class="panel-head-text">' +
      '<h2 id="' + id + '" tabindex="-1" data-focus="' + (focusKey || id) + '">' + esc(title) + '</h2>' +
      (sub ? '<p class="panel-sub">' + esc(sub) + '</p>' : '') + '</div>' + (extra || '') + '</div>';
  }

  function badgeFor(map, state) {
    const b = map[state] || { label: '状态未知', cls: 'neutral', icon: 'info' };
    return '<span class="badge ' + b.cls + '">' + icon(b.icon, 'icon icon-xs') + '<span>' + esc(b.label) + '</span></span>';
  }

  // 离线或版本不兼容时，各管理页共用的恢复提示与动作。
  function serviceNotice(raw, release, subject) {
    const service = raw.service;
    if (service === 'stopped') {
      return notice('neutral', 'info', '服务已停止',
        '手机当前无法连接，恢复服务后才能' + subject + '。',
        '<button type="button" class="btn btn-sm btn-primary" data-action="start-service" data-focus="notice-start">启动服务</button>');
    }
    if (service === 'missing') {
      if (!packageVerified(release)) return notice('danger', 'alert-triangle', '无法安装后台服务', relView(release).detail);
      return notice('neutral', 'info', '后台服务未安装',
        '安装后台服务后才能' + subject + '。',
        '<button type="button" class="btn btn-sm btn-primary" data-action="install-service" data-focus="notice-install">安装后台服务…</button>');
    }
    if (service === 'unavailable') {
      return notice('danger', 'alert-circle', '后台服务不可用',
        str(raw.note) || ('后台服务暂时不可用，请先恢复服务后才能' + subject + '。'),
        '<button type="button" class="btn btn-sm" data-goto="maintenance" data-focus="notice-maintenance">前往维护</button>');
    }
    if (service === 'online' && raw.compatible !== true) {
      const rel = relView(release);
      return notice('warn', 'alert-triangle', '后台服务需要更新',
        rel.state === 'blocked' ? (rel.detail || '当前无法自动更新后台服务。') :
          (rel.detail || ('当前服务版本较旧，更新后才能' + subject + '。')),
        rel.state === 'blocked' || rel.state === 'unavailable' ? '' :
          '<button type="button" class="btn btn-sm btn-primary" data-action="install-service" data-focus="notice-update">更新后台服务…</button>');
    }
    return '';
  }

  // ---------- 概览 ----------

  function taskRowHtml(t) {
    return '<button type="button" class="task-row' + (t.cls ? ' ' + t.cls : '') + '" data-goto="' + esc(t.goto) + '"' +
      (t.gotoIntegration ? ' data-goto-int="' + esc(t.gotoIntegration) + '"' : '') +
      ' data-focus="task-' + esc(t.key) + '">' +
      '<span class="task-icon ' + t.tone + '" aria-hidden="true">' + icon(t.icon, 'icon icon-sm') + '</span>' +
      '<span class="task-text"><span class="task-title">' + esc(t.title) + '</span>' +
      '<span class="task-desc">' + esc(t.desc) + '</span></span>' +
      '<span class="task-cta">' + esc(t.cta) + icon('chevron-right', 'icon icon-xs') + '</span>' +
      '</button>';
  }

  function buildTasks(n) {
    const raw = n.raw;
    const release = n.release;
    const voice = n.voice;
    const integrations = n.integrations;
    const online = isOnline(raw);
    const compatible = raw.compatible === true;
    const faults = [];
    const waiting = [];

    if (!online) {
      if (raw.service === 'stopped') {
        faults.push({
          key: 'stopped', tone: 'danger', icon: 'alert-circle',
          title: '后台服务已停止',
          desc: '手机已断开，可在「维护」里启动后台服务。',
          goto: 'maintenance', cta: '前往维护'
        });
      } else if (raw.service === 'missing') {
        faults.push({
          key: 'missing', tone: 'warn', icon: 'download',
          title: '后台服务未安装',
          desc: '安装墨雀随附的后台服务后，手机连接、看板与集成才可使用。',
          goto: 'maintenance', cta: '前往维护'
        });
      } else {
        faults.push({
          key: 'unavailable', tone: 'danger', icon: 'alert-triangle',
          title: '后台服务不可用',
          desc: str(raw.note) || '后台服务未就绪，请尝试启动或重新安装。',
          goto: 'maintenance', cta: '前往维护'
        });
      }
    } else {
      const rel = relView(release);
      if (release && release.state === 'blocked') {
        faults.push({
          key: 'release', tone: 'danger', icon: 'alert-triangle',
          title: '服务更新已暂缓', desc: str(release.detail, '当前无法更新后台服务。'),
          goto: 'maintenance', cta: '查看原因'
        });
      } else if (release && release.state === 'upgrade') {
        faults.push({
          key: 'release', tone: 'warn', icon: 'download',
          title: '后台服务可更新到 ' + (rel.bundledVersion || '新版本'),
          desc: '当前运行 ' + (rel.version || '较旧版本') + '；更新会重启后台服务。',
          goto: 'maintenance', cta: '查看更新'
        });
      } else if (!compatible) {
        faults.push({
          key: 'release', tone: 'warn', icon: 'alert-triangle',
          title: '后台服务需要更新',
          desc: rel.detail || '当前版本较旧，更新后才能管理集成、语音与设备。',
          goto: 'maintenance', cta: '查看更新'
        });
      }
    }

    if (online && compatible) {
      integrations.forEach(item => {
        const st = ui.integrationStatus(item);
        if (st.kind === 'ok') return;
        const name = itemName(item);
        if (st.kind === 'waiting') {
          waiting.push({
            key: 'int-' + item.id, tone: 'neutral', icon: st.icon,
            title: name + ' ' + st.label, desc: str(item.detail, '正在等待宿主。'),
            goto: 'integrations', gotoIntegration: item.id, cta: '查看集成'
          });
          return;
        }
        let title = name + ' ' + st.label;
        if (st.label === '未安装') title = name + ' 尚未安装';
        else if (st.label === '需更新') title = name + ' 版本不匹配';
        else if (st.label === '需修复') title = name + ' 需要修复';
        else if (st.label === '未检测到') title = name + ' 尚未检测到';
        else if (st.label === '来源冲突') title = name + ' 存在来源冲突';
        faults.push({
          key: 'int-' + item.id, tone: st.cls === 'danger' ? 'danger' : 'warn', icon: st.icon, title: title,
          desc: str(item.detail, '请前往集成页查看详情。'),
          goto: 'integrations', gotoIntegration: item.id, cta: '查看集成'
        });
      });
    }

    if (online && compatible && voice) {
      if (str(voice.installError)) {
        faults.push({
          key: 'voice', tone: 'danger', icon: 'alert-circle',
          title: '本机语音模型安装失败', desc: str(voice.installError),
          goto: 'voice', cta: '查看语音'
        });
      } else if (voice.provider === 'qwen' && voice.installed !== true && voice.installing !== true) {
        faults.push({
          key: 'voice', tone: 'warn', icon: 'mic',
          title: '本机语音模型尚未安装',
          desc: '已选择 Qwen3-ASR 1.7B，但模型尚未安装，本机转写暂不可用。需下载约 2.5 GB 模型。',
          goto: 'voice', cta: '查看语音'
        });
      }
      const devices = Array.isArray(voice.devices) ? voice.devices : [];
      if (devices.length === 0) {
        faults.push({
          key: 'devices', tone: 'neutral', icon: 'phone',
          title: '还没有已授权的手机',
          desc: '在「手机与设备」中生成配对码即可连接手机。',
          goto: 'phone', cta: '查看手机'
        });
      }
    }

    if (str(raw.collectError)) {
      faults.push({
        key: 'collect', tone: 'warn', icon: 'alert-triangle',
        title: '看板会话数据读取失败', desc: str(raw.collectError),
        goto: 'board', cta: '打开看板'
      });
    }

    return { faults: faults, waiting: waiting };
  }

  function chartPanel(n) {
    const integrations = n.integrations;
    const rows = integrations.filter(item => count(item.visible) > 0);
    const totalVisible = integrations.reduce((sum, item) => sum + count(item.visible), 0);
    const totalReady = integrations.reduce((sum, item) => sum + count(item.ready), 0);
    const max = Math.max(1, ...rows.map(item => count(item.visible)));

    const bars = rows.map(item => {
      const visible = count(item.visible);
      const ready = count(item.ready);
      const registered = count(item.registered);
      const pct = Math.max(5, Math.round((visible / max) * 100));
      const name = itemName(item);
      const short = ui.SHORT_NAMES[item.id] || name;
      const tip = name + '：可见 ' + visible + ' · 可回复 ' + ready + ' · 已注册 ' + registered;
      return '<li><button type="button" class="viz-row" data-goto="integrations" data-goto-int="' + esc(item.id) + '"' +
        ' data-focus="viz-' + esc(item.id) + '" data-tip="' + esc(tip) + '"' +
        ' aria-label="' + esc(short + '：' + visible + ' 个可见会话，' + ready + ' 个可回复。前往集成') + '">' +
        '<span class="viz-label">' + esc(short) + '</span>' +
        '<span class="viz-track"><span class="viz-bar" style="width:' + pct + '%"></span></span>' +
        '<span class="viz-value">' + visible + '</span>' +
        '</button></li>';
    }).join('');

    const tableRows = integrations.map(item =>
      '<tr><th scope="row">' + esc(itemName(item)) + '</th><td>' + count(item.registered) + '</td><td>' +
      count(item.ready) + '</td><td>' + count(item.visible) + '</td></tr>'
    ).join('');

    let emptyText = '当前没有看板可见会话。';
    if (!isOnline(n.raw)) emptyText = '后台服务未运行，暂时无法读取会话来源。';
    else if (n.raw.compatible !== true) emptyText = '后台服务需要更新后才能读取会话来源。';
    else if (!integrations.length) emptyText = '后台服务尚未报告集成信息。';

    const body = rows.length
      ? '<ul class="viz-rows" role="list">' + bars + '</ul>'
      : '<div class="calm-state small">' + icon(isOnline(n.raw) && n.raw.compatible === true ? 'check' : 'info', 'icon icon-sm') +
        '<span>' + esc(emptyText) + '</span></div>';

    const table = integrations.length
      ? '<details class="viz-table"><summary>以表格查看计数</summary>' +
        '<div class="table-scroll"><table><caption class="sr-only">各集成会话计数</caption>' +
        '<thead><tr><th scope="col">集成</th><th scope="col">已注册</th><th scope="col">就绪（可回复）</th><th scope="col">可见</th></tr></thead>' +
        '<tbody>' + tableRows + '</tbody></table></div></details>'
      : '';

    return '<section class="panel chart-panel" aria-labelledby="chart-title">' +
      '<div class="panel-head"><div class="panel-head-text">' +
      '<h2 id="chart-title" tabindex="-1" data-focus="chart-title">看板会话来源</h2>' +
      '<p class="panel-sub">' + (integrations.length
        ? '可见 ' + totalVisible + ' 个 · 可回复 ' + totalReady + ' 个'
        : '会话计数') + '</p></div>' +
      '<button type="button" class="link-btn" data-goto="integrations" data-focus="chart-all">全部集成' + icon('chevron-right', 'icon icon-xs') + '</button></div>' +
      body + table + '</section>';
  }

  function renderOverview(input) {
    const n = normalize(input);
    const raw = n.raw;
    const server = n.server;
    const voice = n.voice;
    const release = n.release;
    const online = isOnline(raw);
    const compatible = raw.compatible === true;
    const pendingOp = serviceOpLabel(n.pending);
    const anyBusy = isPending(n);
    const installDisabled = anyBusy || !packageVerified(release);
    const svc = ui.servicePresentation(raw);
    const statusLabel = pendingOp || svc.label;
    const statusTone = pendingOp ? 'busy' : svc.tone;
    const statusMark = statusTone === 'busy'
      ? '<span class="spinner xs light" aria-hidden="true"></span>'
      : '<span class="status-dot ' + esc(statusTone) + '" aria-hidden="true"></span>';

    const tasks = buildTasks(n);
    const faults = tasks.faults;
    const waiting = tasks.waiting;

    const versionTag = online && server && str(server.version)
      ? '<span class="version-tag">v' + esc(str(server.version)) + '</span>' : '';
    const uptime = online && server && typeof server.uptimeSec === 'number' && !pendingOp
      ? '<span class="hero-uptime" data-live="uptime">已运行 ' + esc(ui.fmtUptime(server.uptimeSec)) + '</span>' : '';

    let heroBody;
    if (pendingOp) {
      heroBody = '<p class="hero-recovery">' + esc(serviceOpCopy(n.pending)) + '</p>';
    } else if (online) {
      const lan = server && Array.isArray(server.lan) ? server.lan.filter(a => a && str(a.ip)) : [];
      const meta = '<dl class="hero-meta">' +
        '<div><dt>控制台端口</dt><dd>' + esc(server && Number.isFinite(Number(server.port)) ? server.port : '—') + '</dd></div>' +
        '<div><dt>手机服务端口</dt><dd>' + esc(server && Number.isFinite(Number(server.phonePort)) ? server.phonePort : '—') + '</dd></div>' +
        '<div><dt>局域网</dt><dd>' + (lan.length
          ? lan.map(a => esc(str(a.ip)) + (str(a.iface) ? '<span class="meta-iface">' + esc(str(a.iface)) + '</span>' : '')).join('<span class="sep">·</span>')
          : '未找到地址') + '</dd></div></dl>';
      const devices = voice && Array.isArray(voice.devices) ? voice.devices.length : null;
      const phone = '<div class="hero-phone">' +
        '<span>手机最近访问：<strong data-live="phoneAge">' + esc(ui.fmtPhoneAge(server ? server.phoneAge : null)) + '</strong></span>' +
        (devices !== null
          ? '<span class="dot-sep" aria-hidden="true">·</span><span><strong>' + devices + '</strong> 台已授权</span>'
          : '') +
        '<button type="button" class="link-btn on-dark" data-goto="phone" data-focus="hero-phone">管理手机' + icon('arrow-right', 'icon icon-xs') + '</button>' +
        '</div>';
      heroBody = meta + phone;
    } else if (raw.service === 'stopped') {
      heroBody = '<p class="hero-recovery">手机已断开。启动后台服务后，已配对的设备可以重新连接。</p>' +
        '<div class="hero-actions"><button type="button" class="btn btn-on-dark" data-action="start-service" data-focus="hero-start"' +
        (anyBusy ? ' disabled' : '') + '>' + icon('play', 'icon icon-sm') + '启动服务</button></div>';
    } else if (raw.service === 'missing') {
      heroBody = '<p class="hero-recovery">后台服务尚未安装。安装墨雀随附的后台服务后，手机连接与控制台功能才能使用。</p>' +
        '<div class="hero-actions"><button type="button" class="btn btn-on-dark" data-action="install-service" data-focus="hero-install"' +
        (installDisabled ? ' disabled' : '') + '>' + icon('download', 'icon icon-sm') + '安装后台服务…</button></div>';
    } else {
      heroBody = '<p class="hero-recovery">' + esc(str(raw.note) || '后台服务未就绪，请尝试启动服务或重新安装后台服务。') + '</p>' +
        '<div class="hero-actions">' +
        '<button type="button" class="btn btn-on-dark" data-action="start-service" data-focus="hero-start"' + (anyBusy ? ' disabled' : '') + '>' +
        icon('play', 'icon icon-sm') + '启动服务</button>' +
        '<button type="button" class="link-btn on-dark" data-action="install-service" data-focus="hero-install"' + (installDisabled ? ' disabled' : '') + '>' +
        icon('download', 'icon icon-xs') + '重新安装后台服务…</button>' +
        '</div>';
    }

    const heroLeft = '<div class="hero-main">' +
      '<div class="hero-status-row">' + statusMark +
      '<span class="hero-status-text">' + esc(statusLabel) + '</span>' + uptime + '</div>' +
      '<div class="hero-title-row"><h2 id="hero-title" tabindex="-1" data-focus="hero-title">墨雀后台服务</h2>' + versionTag + '</div>' +
      heroBody + '</div>';

    const rel = relView(release);
    let releaseLine;
    if (rel.state === 'current') releaseLine = rel.version ? '运行 ' + rel.version : '版本信息不可用';
    else if (rel.bundledVersion) releaseLine = (rel.version ? '当前 ' + rel.version + ' → 随附 ' : '随附 ') + rel.bundledVersion;
    else releaseLine = rel.version ? '当前 ' + rel.version : '版本信息不可用';
    const relDetail = rel.detail || (online ? '版本状态未报告。' : '服务离线时无法确认运行版本。');
    const relLink = rel.state === 'upgrade' || (online && !compatible && rel.state !== 'blocked')
      ? '<button type="button" class="hero-link" data-goto="maintenance" data-focus="hero-release">' + (rel.state === 'upgrade' ? '查看更新' : '查看原因') + icon('arrow-right', 'icon icon-xs') + '</button>'
      : rel.state === 'blocked'
        ? '<button type="button" class="hero-link" data-goto="maintenance" data-focus="hero-release">查看原因' + icon('arrow-right', 'icon icon-xs') + '</button>'
        : '';

    const heroSide = '<div class="hero-side">' +
      '<div class="hero-side-label">版本与更新</div>' +
      '<div class="hero-release-line"><span class="hero-release-current">' + esc(releaseLine) + '</span>' +
      ui.releaseBadge(rel.state) + '</div>' +
      '<p class="hero-release-detail">' + esc(relDetail) + '</p>' + relLink + '</div>';

    const faultsHtml = faults.length
      ? '<div class="task-list">' + faults.map(taskRowHtml).join('') + '</div>'
      : '<div class="calm-state">' + icon('check', 'icon icon-sm') +
        '<div><strong>' + (waiting.length ? '没有需要处理的故障' : '所有组件运行正常') + '</strong><p>' +
        (waiting.length
          ? '已配置的集成可正常使用；' + waiting.length + ' 项等待宿主启动，无需修改配置。'
          : (voice && n.integrations.length ? '服务、集成与语音均已配置，可直接使用。' : '后台服务运行正常。')) +
        '</p></div></div>';
    const waitingHtml = waiting.length
      ? '<div class="waiting-group"><div class="waiting-label">等待中 · 无需修改配置</div>' +
        '<div class="task-list waiting-list">' + waiting.map(t => taskRowHtml(Object.assign({}, t, { cls: 'is-waiting' }))).join('') + '</div></div>'
      : '';
    const taskSummary = faults.length
      ? faults.length + ' 项需要处理' + (waiting.length ? ' · ' + waiting.length + ' 项等待中' : '')
      : (waiting.length ? '没有需要处理的故障 · ' + waiting.length + ' 项等待中' : '当前无需操作');

    return viewHead('概览', '后台服务、手机连接与各组件的当前状态。') +
      '<section class="hero' + (raw.service === 'stopped' || raw.service === 'missing' || raw.service === 'unavailable' ? ' is-stopped' : '') + '" aria-labelledby="hero-title">' +
      heroLeft + heroSide + '</section>' +
      '<div class="overview-grid">' +
      '<section class="panel tasks-panel" aria-labelledby="tasks-title">' +
      '<div class="panel-head"><div class="panel-head-text"><h2 id="tasks-title" tabindex="-1" data-focus="tasks-title">需要处理</h2>' +
      '<p class="panel-sub">' + esc(taskSummary) + '</p></div></div>' +
      faultsHtml + waitingHtml + '</section>' +
      chartPanel(n) +
      '</div>';
  }

  // ---------- 集成 ----------

  function integrationRow(item, n) {
    const name = itemName(item);
    const st = ui.integrationStatus(item);
    const compatibleOnline = canMutate(n.raw);
    const voiceInstalling = !!(n.voice && n.voice.installing);
    const hasPending = isPending(n);
    const pending = !!(n.pending && n.pending.kind === 'integration' && n.pending.id === item.id);
    const locked = hasPending || !compatibleOnline || voiceInstalling;
    const error = str(n.integrationErrors[item.id]);
    const actionLabel = str(item.action);
    const writable = WRITABLE_INTEGRATIONS.indexOf(item.id) !== -1;
    const canAct = writable && !!actionLabel;
    const installed = item.installed === true;
    const version = str(item.version);
    const availableVersion = str(item.availableVersion);
    const diskText = installed
      ? '已安装' + (version ? ' · ' + version : '')
      : '未安装' + (availableVersion ? ' · 随附 ' + availableVersion : '');
    const registered = count(item.registered);
    const ready = count(item.ready);
    const visible = count(item.visible);
    const counts = [
      { label: '已注册', value: registered },
      { label: '就绪', value: ready },
      { label: '可见', value: visible }
    ].map(c => '<span class="count' + (c.value ? '' : ' is-zero') + '"><b>' + c.value + '</b><small>' + c.label + '</small></span>').join('');
    const runtime = ui.runtimeText(item.runtime);
    const unavailable = ui.blockedInfo(item.blocked);

    let button = '';
    if (canAct) {
      button = '<button type="button" class="btn btn-sm btn-secondary int-action" data-action="integration" data-id="' + esc(item.id) + '"' +
        ' data-focus="int-action-' + esc(item.id) + '"' + (pending || locked ? ' disabled' : '') +
        (pending ? ' aria-busy="true"' : '') + '>' +
        (pending ? '<span class="spinner xs" aria-hidden="true"></span>' + esc(pendingLabel(actionLabel)) : esc(actionLabel)) +
        '</button>';
    }

    const sessionFacts = item.id === 'vscode'
      ? '<div class="session-facts"><span class="meta-k">会话</span><span class="session-na">仅聚焦终端，不读取会话或回复</span></div>'
      : '<div class="session-facts"><span class="meta-k">会话</span><div class="counts" role="group" aria-label="' +
        esc('会话计数：已注册 ' + registered + '，就绪（可发送回复）' + ready + '，可见 ' + visible) + '">' + counts + '</div></div>';

    return '<article class="integration-row" id="integration-row-' + esc(item.id) + '" tabindex="-1" data-focus="integration-' + esc(item.id) + '"' +
      (n.highlightIntegration === item.id ? ' data-highlight="1"' : '') +
      ' aria-labelledby="int-name-' + esc(item.id) + '">' +
      '<div class="int-head">' +
      '<span class="int-mark" aria-hidden="true">' + esc(ui.MONOGRAMS[item.id] || name.slice(0, 2).toUpperCase()) + '</span>' +
      '<div class="int-title">' +
      '<div class="int-name-line"><h3 id="int-name-' + esc(item.id) + '">' + esc(name) + '</h3>' +
      '<span class="badge ' + st.cls + '">' + icon(st.icon, 'icon icon-xs') + '<span>' + esc(st.label) + '</span></span></div>' +
      '<p class="int-detail">' + esc(str(item.detail) || '后台服务未提供详细信息。') + '</p>' +
      '</div>' + button + '</div>' +
      '<div class="int-meta">' +
      '<div class="disk-fact"><span class="meta-k">' + icon('hard-drive', 'icon icon-xs') + '磁盘安装</span>' +
      '<span class="meta-v' + (installed ? '' : ' is-missing') + '">' + esc(diskText) + '</span></div>' +
      (runtime ? '<div class="disk-fact"><span class="meta-k">宿主运行态</span><span class="meta-v">' + esc(runtime) + '</span></div>' : '') +
      sessionFacts + '</div>' +
      (unavailable ? '<p class="row-status">暂不可回复：' + esc(unavailable.text) + '</p>' : '') +
      (pending ? '<p class="row-status" role="status"><span class="spinner xs" aria-hidden="true"></span>正在执行「' + esc(actionLabel) + '」，完成后会自动刷新状态。</p>' : '') +
      (error
        ? '<div class="row-error" role="alert">' + icon('alert-triangle', 'icon icon-sm') +
          '<div class="row-error-text"><strong>操作未完成</strong><span>' + esc(error) + '</span></div>' +
          (canAct
            ? '<button type="button" class="btn btn-sm" data-action="integration" data-id="' + esc(item.id) + '" data-retry="1"' +
              ' data-focus="int-retry-' + esc(item.id) + '"' + (locked ? ' disabled' : '') + '>重试</button>'
            : '') +
          '</div>'
        : '') +
      '</article>';
  }

  function renderIntegrations(input) {
    const n = normalize(input);
    const raw = n.raw;
    const statuses = n.integrations.map(ui.integrationStatus);
    const okCount = statuses.filter(st => st.kind === 'ok').length;
    const faultCount = statuses.filter(st => st.kind === 'fault').length;
    const waitCount = statuses.filter(st => st.kind === 'waiting').length;
    const summaryParts = [okCount + ' 项已配置'];
    if (faultCount) summaryParts.push(faultCount + ' 项需处理');
    if (waitCount) summaryParts.push(waitCount + ' 项等待中');
    const compatibleOnline = canMutate(raw);
    const summary = compatibleOnline && n.integrations.length
      ? '<div class="head-summary"><span class="summary-line">' + esc(summaryParts.join(' · ')) + '</span></div>'
      : '';
    const noticeHtml = compatibleOnline ? '' : serviceNotice(raw, n.release, '读取集成状态并写入配置');

    let content = '';
    if (compatibleOnline || n.integrations.length) {
      const legend = '<div class="list-legend" aria-label="计数说明">' +
        '<span><strong>磁盘安装</strong> 本机文件与版本</span>' +
        '<span><strong>已注册</strong> 宿主已加载的会话</span>' +
        '<span><strong>就绪</strong> 可发送回复的会话</span>' +
        '<span><strong>可见</strong> 看板列出，含仅进程</span>' +
        '</div>';
      const list = n.integrations.length
        ? '<div class="integration-list">' + n.integrations.map(item => integrationRow(item, n)).join('') + '</div>'
        : '<div class="empty-state">' + icon('info', 'icon icon-md') +
          '<div><strong>尚未报告集成信息</strong><p>后台服务稍后会自动刷新；如果一直如此，请检查服务日志。</p></div></div>';
      content = noticeHtml + '<div class="panel list-panel">' + legend + list + '</div>';
    } else {
      content = noticeHtml;
    }

    return viewHead('集成', '磁盘安装、宿主配置与会话能力分开判断：已配置不等于可发送回复。', summary) + content;
  }

  // ---------- 手机与设备 ----------

  function lanUrl(a, port) {
    const ip = str(a && a.ip);
    if (!ip) return '';
    return 'https://' + ip + (port ? ':' + port : '');
  }

  function renderPhone(input) {
    const n = normalize(input);
    const raw = n.raw;
    const server = n.server;
    const voice = n.voice;
    const release = n.release;
    const online = isOnline(raw);
    const compatibleOnline = canMutate(raw);
    const voiceInstalling = !!(voice && voice.installing);
    const hasPending = isPending(n);
    const devices = voice && Array.isArray(voice.devices) ? voice.devices : null;
    const deviceCount = devices ? devices.length : 0;
    const noticeHtml = compatibleOnline ? '' : serviceNotice(raw, release, '管理手机连接与授权设备');

    let connBadge;
    if (compatibleOnline) connBadge = '<span class="badge ok">' + icon('check', 'icon icon-xs') + '<span>可接收连接</span></span>';
    else if (online) connBadge = '<span class="badge warn">' + icon('alert-triangle', 'icon icon-xs') + '<span>需要更新</span></span>';
    else if (raw.service === 'stopped') connBadge = '<span class="badge neutral">' + icon('clock', 'icon icon-xs') + '<span>服务已停止</span></span>';
    else if (raw.service === 'missing') connBadge = '<span class="badge warn">' + icon('download', 'icon icon-xs') + '<span>未安装</span></span>';
    else connBadge = '<span class="badge danger">' + icon('alert-circle', 'icon icon-xs') + '<span>服务不可用</span></span>';

    const port = server && Number.isFinite(Number(server.phonePort)) ? Number(server.phonePort) : null;
    const lan = server && Array.isArray(server.lan) ? server.lan.filter(a => a && str(a.ip)) : [];
    const lanHtml = server
      ? (lan.length
        ? lan.map(a => '<div class="lan-line"><span class="lan-iface">' + esc(str(a.iface) || 'LAN') + '</span>' +
          '<span class="mono">' + esc(lanUrl(a, port)) + '</span></div>').join('')
        : '<span class="muted">未找到局域网 IP，请在手机上手动填写 Mac 的地址。</span>')
      : '<span class="muted">服务未运行时无法读取局域网地址。</span>';

    const facts = '<dl class="fact-grid">' +
      '<div class="fact"><dt>手机最近访问</dt><dd data-live="phoneAge">' + esc(server ? ui.fmtPhoneAge(server.phoneAge) : '—') + '</dd></div>' +
      '<div class="fact"><dt>已授权设备</dt><dd>' + esc(devices ? deviceCount + ' 台' : '—') + '</dd></div>' +
      '<div class="fact"><dt>手机服务端口</dt><dd>' + esc(port !== null ? port : '—') + (port !== null ? ' <span class="unit">HTTPS</span>' : '') + '</dd></div>' +
      '<div class="fact"><dt>本机控制台端口</dt><dd>' + esc(server && Number.isFinite(Number(server.port)) ? server.port : '—') +
      (server && Number.isFinite(Number(server.port)) ? ' <span class="unit">仅 127.0.0.1</span>' : '') + '</dd></div>' +
      '<div class="fact fact-wide"><dt>局域网地址</dt><dd>' + lanHtml + '</dd></div>' +
      '</dl>';

    const steps = '<ol class="steps">' +
      '<li><span class="step-num" aria-hidden="true">1</span><div><strong>点击下方「生成配对码」</strong><p>配对码只在此页临时显示，离开本页或超时后立即失效。</p></div></li>' +
      '<li><span class="step-num" aria-hidden="true">2</span><div><strong>在手机上找到这台 Mac</strong><p>打开墨雀扫描局域网，或手动填写上方或配对卡片中的局域网地址。</p></div></li>' +
      '<li><span class="step-num" aria-hidden="true">3</span><div><strong>核对指纹并输入配对码</strong><p>确认两端证书指纹一致，再输入本页显示的六位配对码。</p></div></li>' +
      '</ol>' +
      notice('safe', 'shield', '配对码仅临时显示',
        '六位配对码不会提前显示，也不会保存；取消、离开本页或倒计时结束后会自动清除并关闭配对窗口。');

    const pair = n.pairing;
    const pairState = pair ? ui.pairingState(pair.expires, Date.now()) : null;
    const pairActive = !!(pair && pairState && !pairState.expired);
    const pairCancelPending = !!(n.pending && n.pending.kind === 'pair-cancel');
    const pairPending = !!(n.pending && n.pending.kind === 'pair');
    const canOperate = compatibleOnline && !!voice && !voiceInstalling && !hasPending;
    let pairingBody = '';

    if (pairActive) {
      const pairPort = port !== null ? port : '';
      const pairLan = Array.isArray(pair.lan) && pair.lan.length
        ? pair.lan.filter(a => a && str(a.ip))
        : lan;
      const pairLanHtml = pairLan.length
        ? pairLan.map(a => '<div class="lan-line"><span class="lan-iface">' + esc(str(a.iface) || 'LAN') + '</span>' +
          '<span class="mono">' + esc(lanUrl(a, pairPort)) + '</span></div>').join('')
        : '<span class="muted">未报告局域网地址，请在手机上手动填写 Mac 的地址。</span>';
      const fingerprint = ui.groupFingerprint(pair.fingerprint) || '—';
      pairingBody = '<div class="pair-active" role="region" aria-labelledby="pair-active-title" tabindex="-1">' +
        '<div class="pair-active-head"><div><h3 id="pair-active-title" tabindex="-1" data-focus="pair-active-title">正在等待手机配对</h3>' +
        '<p>请在手机上输入下方配对码，并核对证书指纹。</p></div>' +
        '<span class="badge info">' + icon('clock', 'icon icon-xs') + '<span>配对窗口开启</span></span></div>' +
        '<div class="pair-code" aria-label="配对码">' + esc(pair.code) + '</div>' +
        '<dl class="pair-meta">' +
        '<div><dt>证书指纹</dt><dd class="mono">' + esc(fingerprint) + '</dd></div>' +
        '<div><dt>有效时间</dt><dd>剩余 <span id="pair-expiry-value">' + esc(pairState.text) + '</span></dd></div>' +
        '<div class="fact-wide"><dt>配对地址</dt><dd>' + pairLanHtml + '</dd></div>' +
        '</dl>' +
        '<div class="pair-actions">' +
        '<button type="button" class="btn btn-sm btn-danger-outline" data-action="pair-cancel" data-focus="pair-cancel-btn"' +
        (pairCancelPending ? ' disabled aria-busy="true"' : '') + '>' +
        (pairCancelPending ? '<span class="spinner xs" aria-hidden="true"></span>正在取消…' : '取消配对') + '</button>' +
        '<span class="pair-expiry">离开本页或超时会自动取消</span></div></div>';
    } else {
      if (n.pairExpired || (pair && pairState && pairState.expired)) {
        pairingBody += notice('neutral', 'clock', '配对码已过期', '配对码已失效，请重新生成。');
      }
      if (voice && voice.pairing === true) {
        pairingBody += notice('info', 'info', '配对窗口已开启',
          '已有其他入口开启了配对。本页不会显示其他入口生成的配对码。',
          '<button type="button" class="btn btn-sm" data-action="pair-cancel" data-focus="pair-close-external"' +
          (!compatibleOnline || voiceInstalling || hasPending ? ' disabled' : '') + '>' +
          (pairCancelPending ? '<span class="spinner xs" aria-hidden="true"></span>正在关闭…' : '关闭配对窗口') + '</button>');
      }
      let helper = '点击后生成一次性六位配对码，仅临时显示。';
      if (!compatibleOnline) helper = online ? '后台服务更新后才能生成配对码。' : '服务启动或安装后才能生成配对码。';
      else if (!voice) helper = '后台服务尚未报告配对状态，请稍后重试。';
      else if (voiceInstalling) helper = '本机语音模型安装完成后才能生成配对码。';
      else if (voice.pairing === true) helper = '请等待或关闭当前配对窗口后再生成。';
      const pairDisabled = !canOperate || pairPending || (voice && voice.pairing === true);
      pairingBody += '<div class="pair-actions">' +
        '<button type="button" class="btn btn-primary" data-action="pair" data-focus="pair-generate"' +
        (pairDisabled ? ' disabled' : '') + (pairPending ? ' aria-busy="true"' : '') + '>' +
        (pairPending ? '<span class="spinner xs" aria-hidden="true"></span>正在生成配对码…' : icon('shield', 'icon icon-sm') + '生成配对码') +
        '</button><span class="pair-expiry">' + esc(helper) + '</span></div>';
    }

    let devicesBody;
    if (devices === null) {
      devicesBody = '<div class="empty-state">' + icon('lock', 'icon icon-md') +
        '<div><strong>无法读取已授权设备</strong><p>连接兼容且运行中的后台服务后，这里会列出已授权手机。</p></div></div>';
    } else if (devices.length === 0) {
      devicesBody = '<div class="empty-state">' + icon('phone', 'icon icon-md') +
        '<div><strong>还没有已授权的手机</strong><p>点击上方「生成配对码」，在手机上输入配对码并核对指纹后，设备会出现在这里。</p></div></div>';
    } else {
      devicesBody = '<ul class="device-list">' + devices.map(d => {
        const id = str(d.id);
        const name = str(d.name, '未命名设备');
        const date = ui.fmtDate(d.createdAt);
        const revokePending = !!(n.pending && n.pending.kind === 'revoke' && n.pending.id === id);
        const disabled = !compatibleOnline || voiceInstalling || hasPending;
        return '<li class="device-row" data-focus="device-' + esc(id) + '">' +
          '<span class="device-icon" aria-hidden="true">' + icon('phone', 'icon icon-sm') + '</span>' +
          '<div class="device-main"><span class="device-name">' + esc(name) + '</span>' +
          '<span class="device-meta">' + esc(date ? '授权于 ' + date : '已授权') + '</span></div>' +
          '<button type="button" class="btn btn-sm btn-danger-outline" data-action="revoke" data-id="' + esc(id) + '"' +
          ' data-name="' + esc(name) + '" data-focus="revoke-' + esc(id) + '"' +
          (disabled ? ' disabled' : '') + (revokePending ? ' aria-busy="true"' : '') + '>' +
          (revokePending ? '<span class="spinner xs" aria-hidden="true"></span>撤销中…' : '撤销授权') + '</button>' +
          '</li>';
      }).join('') + '</ul>';
    }

    const lead = online && port !== null
      ? '手机通过局域网 HTTPS（端口 ' + port + '）访问墨雀；此处管理连接信息与授权设备。'
      : online
        ? '手机通过局域网 HTTPS 访问墨雀；此处管理连接信息与授权设备。'
        : '服务离线时仅可查看已保存的连接信息；恢复或安装服务后可管理设备。';

    return viewHead('手机与设备', lead) + noticeHtml + '<div class="stack">' +
      '<section class="panel" aria-labelledby="conn-title">' +
      panelHead('conn-title', '连接', '最近一次通过验证的手机请求时间，不代表持续在线。', connBadge) +
      facts + '</section>' +
      '<section class="panel" aria-labelledby="pair-title">' +
      panelHead('pair-title', '配对手机', '配对一次后，看板、通知与语音回复共用同一个后台服务。') +
      steps + pairingBody + '</section>' +
      '<section class="panel" aria-labelledby="devices-title">' +
      panelHead('devices-title', '已授权设备',
        devices === null ? '需要兼容且运行中的后台服务才能读取设备。' :
          devices.length ? '撤销后，设备需要重新配对才能再次使用墨雀。' : '没有已授权的设备。', '', 'devices-title') +
      devicesBody + '</section>' +
      '</div>';
  }

  // ---------- 语音识别 ----------

  function providerCard(opts) {
    const facts = opts.facts.map(f => {
      if (typeof f === 'string') return '<span class="fact-chip">' + esc(f) + '</span>';
      return '<span class="fact-chip' + (f.cls ? ' ' + f.cls : '') + '">' + icon(f.icon || 'check', 'icon icon-xs') + esc(f.text) + '</span>';
    }).join('');
    return '<label class="provider-card' + (opts.selected ? ' is-selected' : '') + '">' +
      '<input type="radio" name="voice-provider" id="provider-radio-' + opts.value + '" value="' + opts.value + '" data-focus="provider-radio-' + opts.value + '"' +
      (opts.selected ? ' checked' : '') + (opts.disabled ? ' disabled' : '') + '>' +
      '<span class="provider-body">' +
      '<span class="provider-head">' +
      '<span class="provider-icon" aria-hidden="true">' + icon(opts.iconName, 'icon icon-sm') + '</span>' +
      '<span class="provider-name">' + esc(opts.name) + ' <span class="tag">' + esc(opts.tag) + '</span></span>' +
      (opts.selected ? '<span class="badge info">' + icon('check', 'icon icon-xs') + '<span>已选择</span></span>' : '') +
      '</span>' +
      '<span class="provider-desc">' + esc(opts.desc) + '</span>' +
      '<span class="provider-facts">' + facts + '</span>' +
      '</span></label>';
  }

  function renderVoice(input) {
    const n = normalize(input);
    const raw = n.raw;
    const voice = n.voice;
    const release = n.release;
    const compatibleOnline = canMutate(raw);
    const head = viewHead('语音识别', '区分已选择的识别方式与当前实际可用的能力；使用 DeepSeek 云端前必须明确同意。');

    if (!compatibleOnline) {
      return head + serviceNotice(raw, release, '读取和更改语音设置');
    }
    if (!voice) {
      return head + notice('neutral', 'info', '尚未读取到语音设置',
        '后台服务稍后会自动刷新；如果一直如此，请重新读取服务状态。',
        '<button type="button" class="btn btn-sm" data-action="refresh-snapshot" data-focus="refresh-voice">重新读取</button>');
    }

    const installing = voice.installing === true;
    const hasPending = isPending(n);
    const pendingProvider = !!(n.pending && n.pending.kind === 'provider');
    const pendingInstall = !!(n.pending && n.pending.kind === 'voice-install');
    const controlsDisabled = hasPending || installing;
    const availability = ui.voiceAvailability(voice);
    const selectedName = voice.provider === 'deepseek' ? 'DeepSeek 云端' : 'Qwen3-ASR 1.7B 本机';

    let modelPanel;
    if (installing) {
      modelPanel = '<div class="model-row" role="status" aria-live="polite">' +
        '<span class="spinner" aria-hidden="true"></span>' +
        '<div class="model-text"><strong>正在下载并安装本机模型…</strong>' +
        '<p>约 2.5 GB，安装完成后自动校验；请保持 Mac 在线，不要退出墨雀。</p></div></div>' +
        '<div class="progress" role="progressbar" aria-label="本机模型安装进度" aria-valuetext="安装中"><span></span></div>';
    } else if (pendingInstall) {
      modelPanel = '<div class="model-row" role="status" aria-live="polite">' +
        '<span class="spinner" aria-hidden="true"></span>' +
        '<div class="model-text"><strong>正在开始安装本机模型…</strong>' +
        '<p>请保持 Mac 在线，不要退出墨雀。</p></div></div>';
    } else if (str(voice.installError)) {
      modelPanel = notice('danger', 'alert-circle', '本机模型安装失败', str(voice.installError),
        '<button type="button" class="btn btn-sm btn-secondary" data-action="install-model" data-focus="voice-install"' +
        (controlsDisabled ? ' disabled' : '') + '>重试安装</button>');
    } else if (voice.installed !== true) {
      modelPanel = '<div class="model-row">' +
        '<span class="model-state warn" aria-hidden="true">' + icon('alert-triangle', 'icon icon-sm') + '</span>' +
        '<div class="model-text"><strong>本机模型尚未安装</strong>' +
        '<p>' + esc(voice.provider === 'qwen'
          ? '当前已选择本机识别，但模型尚未安装，本机转写暂不可用。'
          : '本机模型未安装。') +
        '下载 Qwen3-ASR 1.7B 及依赖约 2.5 GB；需要 Apple Silicon，录音只在本机处理。</p></div>' +
        '<button type="button" class="btn btn-primary" data-action="install-model" data-focus="voice-install"' +
        (controlsDisabled ? ' disabled' : '') + '>安装本机模型</button></div>';
    } else {
      modelPanel = '<div class="model-row">' +
        '<span class="model-state ok" aria-hidden="true">' + icon('check', 'icon icon-sm') + '</span>' +
        '<div class="model-text"><strong>本机模型已安装</strong>' +
        '<p>Qwen3-ASR 1.7B · 约 2.5 GB · 录音在本机处理' +
        esc(voice.provider === 'deepseek' ? '；切回本机时立即可用' : '；当前已选择本机识别') + '。</p></div>' +
        '<span class="badge ok">' + icon('check', 'icon icon-xs') + '<span>可用</span></span></div>';
    }

    const qwenFacts = [
      '免费', '录音不出本机',
      installing
        ? { text: '正在安装', cls: 'warn', icon: 'clock' }
        : voice.installed === true
          ? { text: '模型已安装', cls: 'ok', icon: 'check' }
          : { text: '模型未安装', cls: 'warn', icon: 'alert-triangle' }
    ];

    return head + '<div class="stack">' +
      '<section aria-labelledby="provider-title">' +
      '<div class="subsection-head"><h2 id="provider-title" tabindex="-1" data-focus="provider-title">识别方式</h2>' +
      '<p class="panel-sub">切换只改变之后新录音的处理方式；已完成的回复不受影响。</p></div>' +
      '<div class="voice-selection" aria-label="语音识别：已选择与实际可用状态">' +
      '<div class="selection-cell"><span class="lbl">已选择</span><strong>' + esc(selectedName) + '</strong></div>' +
      '<div class="selection-cell"><span class="lbl">实际可用</span>' +
      '<strong class="selection-value ' + availability.cls + '">' + icon(availability.icon, 'icon icon-xs') + esc(availability.text) + '</strong></div>' +
      '</div>' +
      '<fieldset class="provider-fieldset"' + (controlsDisabled ? ' disabled' : '') + '>' +
      '<legend class="sr-only">语音识别方式</legend>' +
      '<div class="provider-grid">' +
      providerCard({
        value: 'qwen', selected: voice.provider === 'qwen', disabled: controlsDisabled,
        iconName: 'laptop', name: 'Qwen3-ASR 1.7B', tag: '本机',
        desc: '录音留在 Mac 上，由本机模型转写。首次需下载约 2.5 GB 模型，要求 Apple Silicon。',
        facts: qwenFacts
      }) +
      providerCard({
        value: 'deepseek', selected: voice.provider === 'deepseek', disabled: controlsDisabled,
        iconName: 'cloud', name: 'DeepSeek 云端', tag: '云端',
        desc: '录音从 Mac 上传至 DeepSeek 转写，按时长计费。需要 Mac 上已配置 DeepSeek 密钥，手机端需另行确认。',
        facts: ['按录音时长计费', '录音上传云端', '需手机确认']
      }) +
      '</div></fieldset>' +
      (pendingProvider ? '<p class="row-status" role="status"><span class="spinner xs" aria-hidden="true"></span>正在切换识别方式…</p>' : '') +
      (voice.provider === 'deepseek' && !installing
        ? notice('info', 'info', '已选择 DeepSeek 云端识别',
          '实际使用前需在 Mac 配置 DeepSeek 密钥，手机端首次使用时还会再次确认；完成确认前不会上传录音。')
        : '') +
      '</section>' +
      '<section class="panel" id="voice-model-panel" aria-labelledby="voice-model-title">' +
      panelHead('voice-model-title', '本机模型', 'Qwen3-ASR 1.7B 只在这台 Mac 上运行。', '', 'voice-model-title') +
      modelPanel + '</section>' +
      '</div>';
  }

  // ---------- 维护 ----------

  function guardPresentation(n) {
    const raw = n.raw;
    const pending = n.pending;
    if (pending && pending.kind === 'service-install') {
      return {
        tone: 'busy', icon: 'clock',
        title: isOnline(raw) ? '正在更新并重启服务' : '正在安装后台服务',
        desc: '请不要关闭墨雀；完成后此面板会自动刷新。'
      };
    }
    if (pending && pending.kind === 'service-start') return { tone: 'busy', icon: 'clock', title: '正在启动服务', desc: '完成后此面板会自动刷新。' };
    if (pending && pending.kind === 'service-stop') return { tone: 'busy', icon: 'clock', title: '正在停止服务', desc: '完成后此面板会自动刷新。' };
    if (pending && pending.kind === 'service-restart') return { tone: 'busy', icon: 'clock', title: '正在重启服务', desc: '完成后此面板会自动刷新。' };

    if (!isOnline(raw)) {
      if (!packageVerified(n.release)) return { tone: 'danger', icon: 'alert-triangle', title: '安装已暂缓', desc: relView(n.release).detail || '无法核验随附服务，请检查安装包。' };
      if (raw.service === 'stopped') return { tone: '', icon: 'info', title: '服务已停止', desc: '启动后才能检查更新或执行维护操作。' };
      if (raw.service === 'missing') return { tone: '', icon: 'info', title: '后台服务未安装', desc: '安装后可使用手机、看板与集成。' };
      return { tone: 'danger', icon: 'alert-triangle', title: '后台服务不可用', desc: str(raw.note) || '请先恢复后台服务后再执行维护操作。' };
    }
    const rel = relView(n.release);
    if (raw.compatible !== true) {
      if (rel.state === 'blocked') return { tone: 'danger', icon: 'alert-triangle', title: '更新已暂缓', desc: rel.detail || '当前无法自动更新后台服务。' };
      if (rel.state === 'unavailable') return { tone: 'danger', icon: 'alert-triangle', title: '更新信息不可用', desc: rel.detail || '无法核验随附服务，请检查安装包。' };
      return { tone: 'busy', icon: 'alert-triangle', title: '后台服务需要更新', desc: rel.detail || '更新后才能使用集成、语音与设备管理。' };
    }
    if (rel.state === 'upgrade') {
      const devices = n.voice && Array.isArray(n.voice.devices) ? n.voice.devices.length : 0;
      return {
        tone: 'ok', icon: 'shield', title: '更新前检查通过',
        desc: '更新会重启后台服务；' + devices + ' 台已授权手机保留配对，手机会短暂断开。'
      };
    }
    if (rel.state === 'blocked') {
      return { tone: 'danger', icon: 'alert-triangle', title: '更新已暂缓', desc: '未改动已经安装的服务。请核对本机与随附的版本和文件内容。' };
    }
    if (rel.state === 'current') {
      return { tone: 'ok', icon: 'check', title: '当前已是最新版本', desc: '运行版本与墨雀随附版本一致，无需更新。' };
    }
    return { tone: '', icon: 'info', title: '更新信息不可用', desc: rel.detail || '无法核验随附服务，请检查安装包。' };
  }

  function diagSummaryText(summary) {
    const s = summary || {};
    const parts = [(s.pass || 0) + ' 项通过'];
    if (s.wait) parts.push(s.wait + ' 项等待');
    if (s.warn) parts.push(s.warn + ' 项注意');
    if (s.fail) parts.push(s.fail + ' 项失败');
    return parts.join(' · ');
  }

  function renderDiagnostics(diag) {
    const levelMeta = {
      pass: { cls: 'ok', icon: 'check', label: '通过' },
      wait: { cls: 'neutral', icon: 'clock', label: '等待' },
      warn: { cls: 'warn', icon: 'alert-triangle', label: '注意' },
      fail: { cls: 'danger', icon: 'alert-circle', label: '失败' }
    };
    const checks = Array.isArray(diag.checks) ? diag.checks : [];
    return '<div class="diag-result" role="region" aria-label="诊断结果">' +
      '<div class="diag-summary"><strong>' + esc(diagSummaryText(diag.summary)) + '</strong>' +
      '<span>完成于 ' + esc(fmtClock(diag.ranAt)) + '</span></div>' +
      '<ul class="diag-list">' + checks.map(check => {
        const meta = levelMeta[check.level] || levelMeta.warn;
        return '<li class="diag-row">' +
          '<span class="diag-mark ' + meta.cls + '" aria-hidden="true">' + icon(meta.icon, 'icon icon-sm') + '</span>' +
          '<div class="diag-text"><span class="diag-label">' + esc(str(check.label)) + '</span>' +
          '<span class="diag-detail">' + esc(str(check.detail)) + '</span></div>' +
          '<span class="diag-state ' + meta.cls + '">' + meta.label + '</span>' +
          '</li>';
      }).join('') + '</ul></div>';
  }

  function renderMaintenance(input) {
    const n = normalize(input);
    const raw = n.raw;
    const server = n.server;
    const release = n.release;
    const rel = relView(release);
    const voice = n.voice;
    const online = isOnline(raw);
    const compatible = raw.compatible === true;
    const hasPending = isPending(n);
    const voiceInstalling = !!(voice && voice.installing);
    const pendingService = n.pending && typeof n.pending.kind === 'string' && n.pending.kind.indexOf('service-') === 0
      ? n.pending.kind.slice(8) : '';
    const pendingOpLabel = serviceOpLabel(n.pending);
    const guard = guardPresentation(n);

    // 版本与更新面板
    const sameBuild = rel.version && rel.version === rel.bundledVersion && rel.buildId && rel.buildId === rel.bundledBuildId;
    let releaseAction = '';
    if (pendingService === 'install' && online) {
      releaseAction = '<button type="button" class="btn btn-primary" disabled aria-busy="true"><span class="spinner xs" aria-hidden="true"></span>正在更新…</button>';
    } else if (online && (compatible || pendingService === '')) {
      const needsInstall = rel.state === 'upgrade' || !compatible;
      if (rel.state === 'blocked') {
        releaseAction = '<button type="button" class="btn btn-primary" disabled title="' + esc(rel.detail) + '">更新已暂缓</button>';
      } else if (needsInstall && rel.state !== 'unavailable') {
        const disabled = hasPending || voiceInstalling;
        const label = rel.state === 'upgrade' ? '更新并重启服务…' : '更新后台服务…';
        releaseAction = '<button type="button" class="btn btn-primary" data-action="install-service" data-focus="install-service"' +
          (disabled ? ' disabled' : '') + '>' + icon('download', 'icon icon-sm') + esc(label) + '</button>';
      } else if (rel.state === 'unavailable') {
        releaseAction = '<button type="button" class="btn btn-primary" disabled>更新不可用</button>';
      }
    }

    const releasePanel = '<section class="panel" aria-labelledby="release-title">' +
      panelHead('release-title', '版本与更新', '后台服务版本由墨雀应用随附的构建提供。',
        ui.releaseBadge(release ? rel.state : 'unavailable'), 'release-title') +
      '<div class="release-compare">' +
      '<div class="release-col"><span class="lbl">当前运行</span><strong>' + esc(rel.version || '—') + '</strong><span class="mono">build ' + esc(rel.buildId || '—') + '</span></div>' +
      '<div class="release-arrow" aria-hidden="true">' + icon(sameBuild ? 'check' : 'arrow-right', 'icon icon-sm') + '</div>' +
      '<div class="release-col"><span class="lbl">墨雀随附</span><strong>' + esc(rel.bundledVersion || '—') + '</strong><span class="mono">build ' + esc(rel.bundledBuildId || '—') + '</span></div>' +
      '</div>' +
      '<p class="release-detail">' + esc(rel.detail || (release ? '版本状态未报告。' : '未读取到版本信息。')) + '</p>' +
      '<div class="guard-line' + (guard.tone ? ' ' + guard.tone : '') + '">' + icon(guard.icon, 'icon icon-sm') +
      '<div><strong>' + esc(guard.title) + '</strong><span>' + esc(guard.desc) + '</span></div></div>' +
      (releaseAction ? '<div class="panel-actions">' + releaseAction + '</div>' : '') +
      '</section>';

    // 服务控制面板
    const visibleSessions = server && server.sessionCount;
    const deviceCount = voice && Array.isArray(voice.devices) ? voice.devices.length : null;
    const controlSub = online
      ? (Number.isInteger(visibleSessions) ? '看板可见 ' + visibleSessions + ' 个会话。' : '') +
        (deviceCount !== null ? '已授权 ' + deviceCount + ' 台手机。' : '设备信息暂不可读取。')
      : '服务未运行时无法读取会话与设备状态。';
    let offlineNotice = '';
    if (raw.service === 'stopped') {
      offlineNotice = notice('danger', 'alert-circle', '服务已停止',
        '启动后台后，手机看板和回复功能将恢复。',
        '<button type="button" class="btn btn-sm btn-primary" data-action="start-service" data-focus="control-start"' +
        (hasPending ? ' disabled' : '') + '>' +
        (pendingService === 'start' ? '<span class="spinner xs" aria-hidden="true"></span>正在启动…' : '启动服务') + '</button>');
    } else if (raw.service === 'missing') {
      offlineNotice = notice('neutral', 'info', '后台服务尚未安装',
        '安装墨雀随附的后台服务后即可启动手机连接与看板。',
        '<button type="button" class="btn btn-sm btn-primary" data-action="install-service" data-focus="control-install"' +
        (hasPending || !packageVerified(release) ? ' disabled' : '') + '>' +
        (pendingService === 'install' ? '<span class="spinner xs" aria-hidden="true"></span>正在安装…' : '安装后台服务…') + '</button>');
    } else if (raw.service === 'unavailable') {
      offlineNotice = notice('danger', 'alert-circle', '后台服务不可用',
        str(raw.note) || '后台服务未就绪，请尝试启动或重新安装。',
        '<div class="panel-actions">' +
        '<button type="button" class="btn btn-sm btn-primary" data-action="start-service" data-focus="control-start"' + (hasPending ? ' disabled' : '') + '>' +
        (pendingService === 'start' ? '<span class="spinner xs" aria-hidden="true"></span>正在启动…' : '启动服务') + '</button>' +
        '<button type="button" class="btn btn-sm btn-secondary" data-action="install-service" data-focus="control-install"' + (hasPending || !packageVerified(release) ? ' disabled' : '') + '>' +
        (pendingService === 'install' ? '<span class="spinner xs" aria-hidden="true"></span>正在安装…' : '重新安装…') + '</button>' +
        '</div>');
    }
    const pendingRestart = n.pending && n.pending.kind === 'service-restart';
    const pendingStop = n.pending && n.pending.kind === 'service-stop';
    const controlsDisabled = hasPending || voiceInstalling || !online;
    const controlPanel = '<section class="panel" aria-labelledby="control-title">' +
      panelHead('control-title', '服务控制', controlSub,
        pendingOpLabel ? '<span class="badge info">' + icon('clock', 'icon icon-xs') + '<span>' + esc(pendingOpLabel) + '</span></span>' : '',
        'control-title') +
      offlineNotice +
      '<div class="control-list">' +
      '<div class="control-row"><div><strong>重启服务</strong>' +
      '<p>重启期间手机会短暂断开，此窗口会保留。</p></div>' +
      '<button type="button" class="btn btn-secondary" data-action="restart-service" data-focus="restart-service"' +
      (controlsDisabled ? ' disabled' : '') + (pendingRestart ? ' aria-busy="true"' : '') + '>' +
      (pendingRestart ? '<span class="spinner xs" aria-hidden="true"></span>正在重启…' : '重启服务…') + '</button></div>' +
      '<div class="control-row danger-zone"><div><strong>停止服务</strong>' +
      '<p>手机看板将离线。此窗口仍可用，稍后可在此启动服务。</p></div>' +
      '<button type="button" class="btn btn-danger-outline" data-action="stop-service" data-focus="stop-service"' +
      (controlsDisabled ? ' disabled' : '') + (pendingStop ? ' aria-busy="true"' : '') + '>' +
      (pendingStop ? '<span class="spinner xs" aria-hidden="true"></span>正在停止…' : '停止服务…') + '</button></div>' +
      '</div>' +
      (voiceInstalling
        ? '<p class="control-block">' + icon('info', 'icon icon-xs') + '本机语音模型正在安装，完成前暂不能更新、重启或停止服务。</p>'
        : '') +
      '</section>';

    // 诊断面板
    const diagDisabled = n.diagRunning || hasPending || voiceInstalling;
    const diagPanel = '<section class="panel" aria-labelledby="diag-title">' +
      panelHead('diag-title', '诊断', '只读检查服务、端口、版本、集成与语音状态，不修改任何配置。',
        '<button type="button" class="btn btn-sm btn-secondary" data-action="run-diagnostics" data-focus="run-diagnostics"' +
        (diagDisabled ? ' disabled' : '') + (n.diagRunning ? ' aria-busy="true"' : '') + '>' +
        (n.diagRunning ? '<span class="spinner xs" aria-hidden="true"></span>诊断中…' : icon('activity', 'icon icon-xs') + '运行诊断') +
        '</button>', 'diag-title') +
      (n.diagRunning
        ? '<div class="diag-loading" role="status"><span class="spinner" aria-hidden="true"></span>正在检查当前状态…</div>'
        : n.diagResult
          ? renderDiagnostics(n.diagResult)
          : '<p class="muted-line">尚未运行诊断。诊断只读取当前状态，不会修改服务。</p>') +
      '</section>';

    // 日志面板
    const logLines = n.logs[n.logTab] || [];
    const errLen = n.logs.err.length;
    const logsSub = n.logsError
      ? '最近一次读取日志失败；下方保留上次读取的内容。'
      : online
        ? '后台服务的标准输出与错误输出，访问凭据会被隐藏。'
        : '服务离线时仍可尝试读取上次日志。';
    const logText = logLines.length
      ? logLines.join('\n')
      : n.logsLoading ? '正在读取日志…' : (n.logsError ? '（未能读取日志）' : '（空）');
    const logsPanel = '<section class="panel logs-panel" aria-labelledby="logs-title">' +
      '<div class="panel-head logs-head"><div class="panel-head-text">' +
      '<h2 id="logs-title" tabindex="-1" data-focus="logs-title">日志</h2>' +
      '<p class="panel-sub">' + esc(logsSub) + '</p></div>' +
      '<div class="logs-tools">' +
      '<div class="seg" role="group" aria-label="日志输出流">' +
      '<button type="button" class="seg-btn" data-action="log-tab" data-tab="out" data-focus="log-tab-out" aria-pressed="' + (n.logTab === 'out') + '">stdout</button>' +
      '<button type="button" class="seg-btn" data-action="log-tab" data-tab="err" data-focus="log-tab-err" aria-pressed="' + (n.logTab === 'err') + '">stderr' +
      (errLen ? '<span class="seg-count">' + errLen + '</span>' : '') + '</button>' +
      '</div>' +
      '<button type="button" class="btn btn-sm btn-ghost" data-action="refresh-logs" data-focus="refresh-logs"' +
      (n.logsLoading ? ' disabled aria-busy="true"' : '') + '>' +
      (n.logsLoading ? '<span class="spinner xs" aria-hidden="true"></span>读取中…' : icon('refresh', 'icon icon-xs') + '刷新') +
      '</button>' +
      '</div></div>' +
      (n.logsError ? notice('danger', 'alert-circle', '日志读取失败', n.logsError) : '') +
      '<p class="log-meta" role="status">' + esc(n.logsUpdatedAt ? '已刷新于 ' + n.logsUpdatedAt : (n.logsLoading ? '正在读取…' : '尚未读取日志。')) + '</p>' +
      '<pre class="log-view" tabindex="0" data-focus="log-view" aria-label="' + (n.logTab === 'out' ? '标准输出日志' : '错误输出日志') + '">' +
      esc(logText) + '</pre>' +
      '</section>';

    return viewHead('维护', '更新、重启或停止后台服务；变更前会检查状态并请求确认。') +
      '<div class="stack">' + releasePanel + controlPanel + diagPanel + logsPanel + '</div>';
  }

  // ---------- 设置 ----------

  function renderSettings(input) {
    const n = normalize(input);
    const raw = n.raw;
    const server = n.server;
    const settings = n.settings;
    const compatibleOnline = canMutate(raw);
    const hasPending = isPending(n);
    const pendingKind = n.pending ? n.pending.kind : '';
    const login = settings.login === true;
    const approval = settings.approvalRequired === true;
    const notif = settings.notifications;
    const notifBadge = notif === true
      ? '<span class="badge ok">' + icon('check', 'icon icon-xs') + '<span>已允许</span></span>'
      : notif === false
        ? '<span class="badge warn">' + icon('alert-triangle', 'icon icon-xs') + '<span>未允许</span></span>'
        : '<span class="badge neutral">' + icon('info', 'icon icon-xs') + '<span>未知</span></span>';
    const pollVal = n.pollDraft !== null
      ? String(n.pollDraft)
      : (server && Number.isFinite(Number(server.pollSec)) ? String(server.pollSec) : '');
    const pollDisabled = hasPending || !compatibleOnline;
    const loginPending = pendingKind === 'login';
    const notifPending = pendingKind === 'notifications';
    const pollPending = pendingKind === 'poll';

    const loginRow = '<div class="settings-row">' +
      '<div><strong id="login-label">登录时自动启动</strong><p>登录 Mac 后在后台启动墨雀，保留菜单栏快捷入口。' +
      (approval ? ' 登录项等待系统批准，请在系统设置中允许墨雀。' : '') + '</p></div>' +
      '<label class="switch"><input type="checkbox" id="login-toggle" name="login-setting" data-focus="login-toggle"' +
      ' aria-labelledby="login-label"' + (login ? ' checked' : '') + (hasPending ? ' disabled' : '') + '>' +
      '<span class="switch-track" aria-hidden="true"></span>' +
      '<span aria-hidden="true">' + esc(loginPending ? '更新中' : (login ? '已开启' : '已关闭')) + '</span></label>' +
      '</div>';

    const notifRow = '<div class="settings-row">' +
      '<div><strong id="notif-label">系统通知</strong><p>接收任务完成、失败和待处理提醒。' +
      (notif === false ? ' 未允许时可在系统设置中开启通知权限。' : '') + '</p></div>' +
      '<div class="settings-control">' + notifBadge +
      '<button type="button" class="btn btn-sm btn-secondary" data-action="check-notifications" data-focus="check-notifications"' +
      (hasPending ? ' disabled' : '') + (notifPending ? ' aria-busy="true"' : '') + '>' +
      (notifPending ? '<span class="spinner xs" aria-hidden="true"></span>正在打开…' : '打开通知设置') +
      '</button></div></div>';

    const pollHelp = compatibleOnline
      ? '可设为 5 到 120 之间的整数。'
      : (raw.service === 'online' ? '后台服务更新后才能修改轮询间隔。' : '后台服务启动后才能修改轮询间隔。');

    const pollPanel = '<section class="panel" aria-labelledby="poll-title">' +
      panelHead('poll-title', '后台轮询', '只调整手机后台检查通知的频率，不影响前台看板。', '', 'poll-title') +
      '<form class="poll-form" id="poll-form" novalidate>' +
      '<div class="field">' +
      '<label for="poll-input">间隔（秒）</label>' +
      '<input type="number" id="poll-input" name="pollSeconds" data-focus="poll-input" min="5" max="120" step="1" inputmode="numeric"' +
      ' value="' + esc(pollVal) + '"' + (pollDisabled ? ' disabled' : '') +
      (n.pollError
        ? ' aria-invalid="true" aria-describedby="poll-error"'
        : ' aria-describedby="poll-help"') + '>' +
      '</div>' +
      '<button type="submit" class="btn btn-primary" data-focus="save-poll"' +
      (pollDisabled ? ' disabled' : '') + (pollPending ? ' aria-busy="true"' : '') + '>' +
      (pollPending ? '<span class="spinner xs" aria-hidden="true"></span>保存中…' : '保存') + '</button>' +
      '</form>' +
      '<p class="muted-line" id="poll-help">' + esc(pollHelp) + '</p>' +
      '<p class="field-error" id="poll-error" role="alert"' + (n.pollError ? '' : ' hidden') + '>' + esc(n.pollError) + '</p>' +
      '</section>';

    return viewHead('设置', '控制墨雀随 Mac 启动、通知权限与后台轮询间隔。') +
      '<div class="stack">' +
      '<section class="panel" aria-labelledby="system-title">' +
      panelHead('system-title', '系统', '随 Mac 启动与系统通知权限。') +
      loginRow + notifRow +
      '</section>' +
      pollPanel +
      '</div>';
  }

  // ---------- 路由分发 ----------

  const RENDERERS = {
    overview: renderOverview,
    integrations: renderIntegrations,
    phone: renderPhone,
    voice: renderVoice,
    maintenance: renderMaintenance,
    settings: renderSettings
  };

  function render(route, ctx) {
    if (route === 'board') return '';
    const fn = RENDERERS[route] || renderOverview;
    return fn(ctx);
  }

  NS.views = Object.freeze({
    render: render,
    overview: renderOverview,
    integrations: renderIntegrations,
    phone: renderPhone,
    voice: renderVoice,
    maintenance: renderMaintenance,
    settings: renderSettings,
    diagSummaryText: diagSummaryText
  });
})(typeof window !== 'undefined' ? window : globalThis);
