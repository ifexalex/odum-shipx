// Apply the saved (or system) color scheme before first paint to avoid a
// light-mode flash. Mirrors src/design/colorScheme.tsx. Kept as an external
// same-origin file (not inline) so the strict CSP script-src 'self' allows it
// without 'unsafe-inline' or a per-build hash.
;(function () {
  try {
    var pref = localStorage.getItem('shipx-color-scheme') || 'system'
    var dark =
      pref === 'dark' ||
      (pref === 'system' &&
        window.matchMedia &&
        window.matchMedia('(prefers-color-scheme: dark)').matches)
    var resolved = dark ? 'dark' : 'light'
    document.documentElement.dataset.theme = resolved
    var meta = document.querySelector('meta[name="theme-color"]')
    if (meta) meta.setAttribute('content', dark ? '#0f1310' : '#f3f4f6')
  } catch (e) {
    document.documentElement.dataset.theme = 'light'
  }
})()
