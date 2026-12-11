(() => {
  const key = 'patchplan-theme';
  const system = matchMedia('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  let preferred;

  function readPreference() {
    try {
      const value = localStorage.getItem(key);
      return value === 'light' || value === 'dark' ? value : undefined;
    } catch { return undefined; }
  }

  function sync() {
    const dark = root.dataset.theme === 'dark';
    for (const button of document.querySelectorAll('[data-theme-toggle]')) {
      button.setAttribute('aria-pressed', String(dark));
    }
    const actions = document.querySelector('body[data-home-sign-in] .top-options');
    if (actions && !actions.querySelector('.sign-out')) {
      const form = document.createElement('form');
      form.className = 'sign-out';
      form.method = 'post';
      form.action = '/logout';
      const button = document.createElement('button');
      button.type = 'submit';
      button.className = 'button';
      button.textContent = 'Sign out';
      form.append(button);
      actions.append(form);
    }
  }

  function apply() {
    root.dataset.theme = preferred ?? (system.matches ? 'dark' : 'light');
    sync();
  }

  preferred = readPreference();
  apply();
  system.addEventListener('change', apply);
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) {
      preferred = readPreference();
      apply();
    }
  });
  document.addEventListener('DOMContentLoaded', sync);
  document.addEventListener('click', event => {
    if (event.target.closest('[data-theme-toggle]')) {
      preferred = root.dataset.theme === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(key, preferred); } catch { /* Keep the choice on this page. */ }
      apply();
    }
    const menu = event.target.closest('[data-menu-toggle]');
    if (menu) menu.setAttribute('aria-expanded', String(document.body.classList.toggle('menu-open')));
  });
  window.patchplanTheme = { sync };
})();
