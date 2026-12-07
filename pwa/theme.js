// Applies the saved theme before the page paints, then wires the System / Light / Dark switch.
(() => {
  const key = 'pandar-theme';
  const root = document.documentElement;
  const dark = matchMedia('(prefers-color-scheme: dark)');
  const read = () => { try { return localStorage.getItem(key) || 'system'; } catch { return 'system'; } };
  function apply(choice) {
    if (choice === 'light' || choice === 'dark') root.dataset.theme = choice; else delete root.dataset.theme;
    const isDark = choice === 'dark' || (choice !== 'light' && dark.matches);
    // The installed app's title bar follows the theme, not only the device setting.
    document.querySelectorAll('meta[name="theme-color"]').forEach(meta => { meta.content = isDark ? '#0d1225' : '#f5f3ee'; });
    document.querySelectorAll('[data-theme-choice]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.themeChoice === choice)));
  }
  apply(read());
  dark.addEventListener('change', () => apply(read()));
  document.addEventListener('DOMContentLoaded', () => {
    apply(read());
    document.querySelectorAll('[data-theme-choice]').forEach(button => button.addEventListener('click', () => {
      try { localStorage.setItem(key, button.dataset.themeChoice); } catch {}
      apply(button.dataset.themeChoice);
    }));
  });
})();
