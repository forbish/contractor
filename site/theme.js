const theme = document.querySelector('#theme');
const themeKey = 'vendored-theme';
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
const page = document.documentElement;
let preference;
try {
  const saved = localStorage.getItem(themeKey);
  if (saved === 'light' || saved === 'dark') preference = saved;
} catch {
  // Theme selection still works if the browser blocks storage.
}

function updateThemeButton() {
  const current = preference ?? (systemTheme.matches ? 'dark' : 'light');
  page.dataset.theme = current;
  const next = current === 'dark' ? 'light' : 'dark';
  theme.dataset.current = current;
  theme.dataset.next = next;
  theme.title = `Switch to ${next} mode`;
  theme.setAttribute('aria-label', theme.title);
}

updateThemeButton();
theme.hidden = false;
systemTheme.addEventListener('change', updateThemeButton);
theme.addEventListener('click', () => {
  preference = theme.dataset.next;
  updateThemeButton();
  try {
    localStorage.setItem(themeKey, page.dataset.theme);
  } catch {
    // Leave the selected theme active for this page.
  }
});
