export function canRefreshInBackground() {
  return !document.hidden && !document.querySelector('dialog[open], main details[open]') &&
    !document.activeElement?.matches('input, select, textarea, [contenteditable], button:focus-visible, a:focus-visible');
}

export function startAutoRefresh(refresh) {
  let refreshing = false;
  setInterval(async ()=>{
    if (refreshing || !canRefreshInBackground()) return;
    refreshing = true;
    try {
      await refresh();
    } catch {
      // Keep the last successful view. The next interval will retry.
    } finally { refreshing = false; }
  },30000);
}
