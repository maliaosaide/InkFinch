function pageDetail(directions) {
  const detail = document.getElementById('detail');
  if (!detail || document.hidden) return;
  const height = detail.clientHeight, end = detail.scrollHeight - height;
  if (!height || end <= 0) return;

  // 横屏时保留约两行上下文，方便读跨页的段落和代码。
  const dock = document.querySelector?.('#dock[data-open=true]');
  const page = Math.round(Math.max(0, height - (dock?.offsetHeight || 0)) * 0.85);
  let top = detail.scrollTop;
  for (const direction of directions) {
    top = Math.max(0, Math.min(end, top + direction * page));
  }
  detail.scrollTop = top;
}
