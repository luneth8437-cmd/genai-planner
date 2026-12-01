// Shared theme boot: must match the helper's THEME_KEY in web/app.js and run before
// first paint, so the page never flashes the other theme.
try {
  var stored = localStorage.getItem('tum-ui-theme');
  document.documentElement.dataset.theme = stored === 'dark' ? 'dark' : 'light';
} catch (error) {
  document.documentElement.dataset.theme = 'light';
}
