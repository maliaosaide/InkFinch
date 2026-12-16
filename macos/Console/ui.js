/*
 * 墨雀控制台 — 纯格式化与显示口径（不访问原生桥，不发起网络请求）。
 */
(function (global) {
  'use strict';

  const NS = global.InkFinchConsole = global.InkFinchConsole || {};
  const MONOGRAMS = { claude: 'CC', cc: 'CC', pi: 'pi', omp: 'OMP', dsh: 'DSH', codex: 'CDX', vscode: 'VS' };
  const SHORT_NAMES = { claude: 'Claude Code', cc: 'Claude Code', pi: 'pi', omp: 'OMP', dsh: 'DSH', codex: 'Codex', vscode: 'VS Code' };

  const RELEASE_BADGES = {
    current: { label: '已是最新', cls: 'ok', icon: 'check' },
    upgrade: { label: '可更新', cls: 'warn', icon: 'download' },
    blocked: { label: '更新受阻', cls: 'danger', icon: 'alert-triangle' },
    unavailable: { label: '不可用', cls: 'neutral', icon: 'clock' }
  };

  function esc(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function str(value, fallback) {
    if (typeof value === 'string' && value.trim()) return value;
    if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    return fallback === undefined ? '' : fallback;
  }

  function icon(name, cls) {
    return '<svg class="' + (cls || 'icon') + '" aria-hidden="true"><use href="#i-' + name + '"></use></svg>';
  }

  function fmtUptime(sec) {
    if (typeof sec !== 'number' || !Number.isFinite(sec) || sec < 0) return '';
    const s = Math.floor(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (h) return h + ' 小时 ' + m + ' 分';
    if (m) return m + ' 分 ' + (s % 60) + ' 秒';
    return s + ' 秒';
  }

  function fmtPhoneAge(age) {
    if (age === null || age === undefined || !Number.isFinite(Number(age))) return '暂无访问';
    const s = Math.max(0, Math.floor(Number(age)));
    if (s < 10) return '刚刚';
    if (s < 60) return s + ' 秒前';
    if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
    if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
    return Math.floor(s / 86400) + ' 天前';
  }

  function fmtDate(value) {
    if (value === null || value === undefined || value === '') return '';
    let ms = NaN;
    if (typeof value === 'number' && Number.isFinite(value)) {
      ms = value < 1e12 ? value * 1000 : value;
    } else if (typeof value === 'string') {
      const numeric = Number(value);
      if (Number.isFinite(numeric)) ms = numeric < 1e12 ? numeric * 1000 : numeric;
      else ms = Date.parse(value);
    }
    if (!Number.isFinite(ms)) return '';
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日';
  }

  function groupFingerprint(value) {
    const fp = str(value).trim();
    if (!fp) return '';
    if (/[\s:]/.test(fp)) return fp;
    return fp.replace(/(.{4})/g, '$1 ').trim();
  }

  function pairingState(expires, nowMs) {
    const exp = Number(expires);
    const now = typeof nowMs === 'number' ? nowMs : Date.now();
    if (!Number.isFinite(exp)) return { expired: true, text: '00:00', remaining: 0 };
    const remaining = Math.max(0, Math.ceil(exp - now / 1000));
    const m = Math.floor(remaining / 60);
    const s = remaining % 60;
    return {
      expired: remaining <= 0,
      remaining: remaining,
      text: String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0')
    };
  }

  function isBusyText(text) {
    return /忙碌|繁忙/.test(str(text));
  }

  // 后台按会话汇总不可回复原因；这不等同于插件未安装或需要修复。
  function blockedInfo(blocked) {
    if (!blocked || typeof blocked !== 'object') return null;
    const reasons = Object.entries(blocked)
      .filter(([, count]) => Number.isInteger(count) && count > 0)
      .map(([reason, count]) => reason + ' × ' + count);
    return reasons.length ? { text: reasons.join(' · ') } : null;
  }

  function integrationStatus(item) {
    const state = item && item.state;
    const detail = str(item && item.detail);
    const blocked = blockedInfo(item && item.blocked);
    if (state === 'ready') return { kind: 'ok', label: '已配置', cls: 'ok', icon: 'check' };
    if (state === 'unavailable') return { kind: 'waiting', label: '等待宿主', cls: 'neutral', icon: 'clock' };
    if (state === 'repair' && (isBusyText(detail) || isBusyText(blocked && blocked.text))) {
      return { kind: 'waiting', label: '宿主忙碌', cls: 'neutral', icon: 'clock' };
    }
    if (item && item.id === 'vscode' && state === 'missing') return { kind: 'fault', label: '未检测到', cls: 'warn', icon: 'alert-triangle' };
    const map = {
      missing: { label: '未安装', cls: 'warn', icon: 'download' },
      outdated: { label: '需更新', cls: 'warn', icon: 'alert-triangle' },
      repair: { label: '需修复', cls: 'warn', icon: 'wrench' },
      conflict: { label: '来源冲突', cls: 'danger', icon: 'alert-circle' }
    };
    const info = map[state] || { label: '状态未知', cls: 'neutral', icon: 'info' };
    return { kind: 'fault', label: info.label, cls: info.cls, icon: info.icon };
  }

  function runtimeText(runtime) {
    if (!runtime || typeof runtime !== 'object') return '';
    const parts = [];
    if (typeof runtime.connected === 'boolean') parts.push(runtime.connected ? '宿主已连接' : '宿主未连接');
    if (runtime.connected && Number.isInteger(runtime.loaded)) parts.push('已加载 ' + runtime.loaded + ' 个线程');
    if (str(runtime.detail)) parts.push(str(runtime.detail));
    return parts.join(' · ');
  }

  function releaseBadge(state) {
    const info = RELEASE_BADGES[state] || { label: '状态未知', cls: 'neutral', icon: 'info' };
    return '<span class="badge ' + info.cls + '">' + icon(info.icon, 'icon icon-xs') + '<span>' + esc(info.label) + '</span></span>';
  }

  function servicePresentation(snap) {
    if (!snap) return { label: '正在读取服务状态…', tone: 'neutral', mark: 'loading' };
    const service = snap.service;
    if (service === 'online') {
      if (snap.compatible === true) return { label: '服务运行中', tone: 'ok', mark: 'dot' };
      return { label: '服务运行中 · 需要更新', tone: 'warn', mark: 'dot' };
    }
    if (service === 'stopped') return { label: '后台服务已停止', tone: 'danger', mark: 'dot' };
    if (service === 'missing') return { label: '后台服务未安装', tone: 'warn', mark: 'dot' };
    if (service === 'unavailable') return { label: '后台服务不可用', tone: 'danger', mark: 'dot' };
    return { label: '服务状态未知', tone: 'neutral', mark: 'dot' };
  }

  function canReadBoard(snap) {
    return !!(snap && snap.service === 'online');
  }

  function canMutate(snap) {
    return !!(snap && snap.service === 'online' && snap.compatible === true);
  }

  function voiceAvailability(voice) {
    if (!voice) return { text: '尚不可用', cls: 'warn', icon: 'alert-triangle' };
    if (voice.provider === 'deepseek') {
      return { text: '云端识别需在 Mac 配置密钥，并由手机端确认', cls: 'info', icon: 'clock' };
    }
    if (voice.installed === true) return { text: '本机模型已安装，可转写', cls: 'ok', icon: 'check' };
    return { text: '已选择本机，但模型尚未安装，暂不可用', cls: 'warn', icon: 'alert-triangle' };
  }

  function updateBanner(snap) {
    if (!snap || snap.service !== 'online' || snap.compatible === true) return null;
    const rel = snap.release || {};
    if (rel.state === 'upgrade' && str(rel.bundledVersion)) {
      const current = str(rel.version);
      return {
        tone: 'warn',
        title: '后台服务可更新到 ' + str(rel.bundledVersion),
        text: (current ? '当前运行 ' + current + '，' : '当前版本较旧，') + '更新后才能使用集成、语音与设备管理。',
        action: 'update',
        button: '更新后台服务…'
      };
    }
    return {
      tone: 'danger',
      title: '后台服务版本不兼容',
      text: str(rel.detail, '请更新后台服务后再管理集成、语音与设备。'),
      action: 'update',
      button: '更新后台服务…'
    };
  }

  function integrationSummary(integrations) {
    const list = Array.isArray(integrations) ? integrations : [];
    const statuses = list.map(integrationStatus);
    return {
      total: list.length,
      ok: statuses.filter(function (s) { return s.kind === 'ok'; }).length,
      faults: statuses.filter(function (s) { return s.kind === 'fault'; }).length,
      waiting: statuses.filter(function (s) { return s.kind === 'waiting'; }).length
    };
  }

  function diagnostics(snap) {
    const checks = [];
    if (!snap) return { checks: checks, summary: { pass: 0, wait: 0, warn: 0, fail: 0 } };
    const server = snap.server || null;
    const rel = snap.release || null;
    const voice = snap.voice || null;
    const integrations = Array.isArray(snap.integrations) ? snap.integrations : [];
    const online = snap.service === 'online';

    if (online) {
      const version = server && str(server.version) ? 'v' + str(server.version) : '版本未知';
      checks.push({
        id: 'service', label: '后台服务', level: snap.compatible === true ? 'pass' : 'warn',
        detail: version + (snap.compatible === true ? '' : ' · 版本不兼容')
      });
    } else {
      const labels = { stopped: '服务已停止', missing: '服务未安装', unavailable: '服务不可用' };
      checks.push({ id: 'service', label: '后台服务', level: 'fail', detail: (labels[snap.service] || '服务状态未知') + (str(snap.note) ? ' · ' + str(snap.note) : '') });
    }

    if (online && server && Number.isFinite(Number(server.port))) {
      checks.push({
        id: 'console', label: '控制台端口', level: 'pass',
        detail: String(server.port) + (Number.isFinite(Number(server.pid)) ? ' · PID ' + server.pid : '')
      });
    } else {
      checks.push({ id: 'console', label: '控制台端口', level: 'fail', detail: '服务未运行时无法读取控制台端口。' });
    }

    if (online && server && Number.isFinite(Number(server.phonePort))) {
      checks.push({
        id: 'phone', label: '手机服务端口', level: 'pass',
        detail: 'HTTPS ' + server.phonePort + (server.lan && server.lan.length ? ' · 局域网 ' + server.lan.map(function (a) { return str(a.ip); }).filter(Boolean).join('、') : '')
      });
    } else {
      checks.push({ id: 'phone', label: '手机服务端口', level: 'fail', detail: '服务未运行时无法读取手机服务端口。' });
    }

    if (server && Array.isArray(server.lan) && server.lan.length) {
      checks.push({
        id: 'lan', label: '局域网地址', level: 'pass',
        detail: server.lan.map(function (a) { return (str(a.iface) ? a.iface + ' ' : '') + str(a.ip); }).filter(Boolean).join(' · ')
      });
    } else {
      checks.push({ id: 'lan', label: '局域网地址', level: online ? 'warn' : 'fail', detail: online ? '未报告局域网地址，请检查 Mac 网络连接。' : '服务未运行。' });
    }

    if (rel && snap.compatible === true && rel.state === 'current') {
      checks.push({ id: 'release', label: '版本与更新', level: 'pass', detail: '运行版本与随附版本一致（' + str(rel.version) + '）。' });
    } else if (rel && rel.state === 'upgrade') {
      checks.push({ id: 'release', label: '版本与更新', level: 'warn', detail: '可更新到 ' + str(rel.bundledVersion) + '：' + str(rel.detail) });
    } else if (rel && rel.state === 'blocked') {
      checks.push({ id: 'release', label: '版本与更新', level: 'fail', detail: '更新受阻：' + str(rel.detail) });
    } else if (rel) {
      checks.push({ id: 'release', label: '版本与更新', level: snap.compatible === true ? 'pass' : 'warn', detail: str(rel.detail, '版本状态未报告。') });
    } else {
      checks.push({ id: 'release', label: '版本与更新', level: 'warn', detail: '未读取到版本信息。' });
    }

    if (!snap.compatible || !online) {
      checks.push({ id: 'integrations', label: '集成状态', level: 'wait', detail: '需要兼容且运行中的后台服务才能读取集成状态。' });
    } else if (!integrations.length) {
      checks.push({ id: 'integrations', label: '集成状态', level: 'wait', detail: '后台服务尚未报告集成信息。' });
    } else {
      const faults = [];
      const waiting = [];
      integrations.forEach(function (item) {
        const st = integrationStatus(item);
        if (st.kind === 'fault') faults.push(str(item.name, item.id) + '（' + st.label + '）');
        else if (st.kind === 'waiting') waiting.push(str(item.name, item.id) + '（' + st.label + '）');
      });
      if (faults.length) {
        checks.push({
          id: 'integrations', label: '集成状态', level: 'warn',
          detail: faults.join('、') + (waiting.length ? '；等待中：' + waiting.join('、') : '')
        });
      } else if (waiting.length) {
        checks.push({ id: 'integrations', label: '集成状态', level: 'wait', detail: waiting.join('、') });
      } else {
        checks.push({ id: 'integrations', label: '集成状态', level: 'pass', detail: integrations.length + ' 项集成均已配置。' });
      }
    }

    if (!voice) {
      checks.push({ id: 'voice', label: '语音识别', level: 'wait', detail: '需要兼容的后台服务才能读取语音识别状态。' });
    } else if (voice.provider === 'deepseek') {
      checks.push({ id: 'voice', label: '语音识别', level: 'pass', detail: '已选择 DeepSeek 云端识别；需 Mac 密钥并由手机端确认。' });
    } else if (voice.installed === true) {
      checks.push({ id: 'voice', label: '语音识别', level: 'pass', detail: '已选择 Qwen3-ASR 1.7B，本机模型已安装。' });
    } else if (str(voice.installError)) {
      checks.push({ id: 'voice', label: '语音识别', level: 'fail', detail: '本机模型未安装：' + str(voice.installError) });
    } else {
      checks.push({ id: 'voice', label: '语音识别', level: 'warn', detail: '已选择 Qwen3-ASR 1.7B，但本机模型尚未安装，暂不可用。' });
    }

    const summary = {
      pass: checks.filter(function (c) { return c.level === 'pass'; }).length,
      wait: checks.filter(function (c) { return c.level === 'wait'; }).length,
      warn: checks.filter(function (c) { return c.level === 'warn'; }).length,
      fail: checks.filter(function (c) { return c.level === 'fail'; }).length
    };
    return { checks: checks, summary: summary };
  }

  NS.ui = Object.freeze({
    esc: esc,
    str: str,
    icon: icon,
    fmtUptime: fmtUptime,
    fmtPhoneAge: fmtPhoneAge,
    fmtDate: fmtDate,
    groupFingerprint: groupFingerprint,
    pairingState: pairingState,
    blockedInfo: blockedInfo,
    integrationStatus: integrationStatus,
    runtimeText: runtimeText,
    releaseBadge: releaseBadge,
    servicePresentation: servicePresentation,
    canReadBoard: canReadBoard,
    canMutate: canMutate,
    voiceAvailability: voiceAvailability,
    updateBanner: updateBanner,
    integrationSummary: integrationSummary,
    diagnostics: diagnostics,
    MONOGRAMS: MONOGRAMS,
    SHORT_NAMES: SHORT_NAMES
  });
})(typeof window !== 'undefined' ? window : globalThis);
