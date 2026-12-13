// DSH 的 Web 模块入口。仅使用宿主给出的服务，不读 DOM 内容或模拟输入。
window.__ModuleLoader__.load({
  id: 'dsh-inkfinch',
  factory() {
    const inject = ['sessions', 'workspaces', 'uiWorkspace'];
    function apply(ctx) {
      ctx.effect(() => {
        const controller = new AbortController();
        const {signal} = controller;
        const rpc = (method, data) => fetch('api/inkfinch/focus', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, signal,
          body: JSON.stringify({method, ...data}),
        });
        const active = () => !signal.aborted && document.hasFocus() && !document.hidden;
        const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

        async function reveal({ticket, expires}) {
          while (!signal.aborted && Date.now() < expires) {
            if (active() && ctx.sessions.list.getSnapshot().phase === 'ready' &&
                ctx.workspaces.list.getSnapshot().phase === 'ready') break;
            await sleep(100);
          }
          if (!active() || Date.now() >= expires) return;
          const claim = await rpc('claim', {ticket});
          const sessionId = claim.ok && await claim.json();
          if (!sessionId) return;
          const workspace = ctx.workspaces.list.getSnapshot();
          const sessions = ctx.sessions.list.getSnapshot();
          if (!active() || Date.now() >= expires || sessions.phase !== 'ready' || workspace.phase !== 'ready') return 'unavailable';
          if (workspace.archivedSessionIds.includes(sessionId)) return 'archived';
          if (sessions.byId[sessionId]?.id !== sessionId) return 'missing';
          ctx.uiWorkspace.openSession(sessionId);
          // 以工作区实际持有的主视图为准，不能把唤起应用视作跳转成功。
          for (let i = 0; i < 20 && active() && Date.now() < expires; i++) {
            const current = ctx.sessions.list.getSnapshot().byId[sessionId];
            if (current?.retainedBy?.mainView > 0) return 'selected';
            await sleep(50);
          }
          return 'unavailable';
        }

        let polling = false;
        async function poll() {
          if (polling || !active()) return;
          polling = true;
          try {
            while (active()) {
              try {
                const response = await rpc('take', {});
                if (signal.aborted) break;
                if (!response.ok) throw new Error();
                const request = await response.json();
                if (!request) continue;
                const status = await reveal(request).catch(() => 'unavailable');
                if (status && !signal.aborted) await rpc('ack', {ticket: request.ticket, status});
              } catch {
                if (active()) await sleep(1500);
              }
            }
          } finally { polling = false; }
        }
        window.addEventListener('focus', poll);
        document.addEventListener('visibilitychange', poll);
        void poll();
        return () => {
          controller.abort();
          window.removeEventListener('focus', poll);
          document.removeEventListener('visibilitychange', poll);
        };
      }, 'inkfinch: 当前会话定位');
    }
    return {inject, apply};
  },
  meta: () => ({stylesheets: {}}),
});
