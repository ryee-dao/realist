// Run with: node src/lib/theme.test.mjs
// public/theme.js picks the colour theme before first paint: ?theme= wins, then a saved choice, else light. The
// visitor's system setting (prefers-color-scheme) is never consulted, so a first visit is always light.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const code = readFileSync(new URL('../../public/theme.js', import.meta.url), 'utf8')

function run({ search = '', saved = null, systemDark = false, storageThrows = false } = {}) {
  const meta = { content: '#f8f5f0', setAttribute(k, v) { this[k] = v } }
  const html = { dataset: {} }
  const document = { documentElement: html, querySelector: () => meta }
  const localStorage = { getItem: (k) => { if (storageThrows) throw new Error('blocked'); return k === 'realist-theme' ? saved : null } }
  const matchMedia = () => ({ matches: systemDark })
  vm.runInNewContext(code, { document, localStorage, location: { search }, URLSearchParams, matchMedia, window: { matchMedia } })
  return { theme: html.dataset.theme, color: meta.content }
}

// 1. a first visit is light, even when the system asks for dark
assert.deepEqual(run(), { theme: 'light', color: '#f8f5f0' })
assert.equal(run({ systemDark: true }).theme, 'light')
// 2. a saved choice is kept, and dark sets the browser's bar colour to match
assert.deepEqual(run({ saved: 'dark' }), { theme: 'dark', color: '#1b1917' })
assert.equal(run({ saved: 'light', systemDark: true }).theme, 'light')
// 3. ?theme= wins over the saved choice; junk values are ignored
assert.equal(run({ search: '?theme=dark', saved: 'light' }).theme, 'dark')
assert.equal(run({ search: '?theme=light', saved: 'dark' }).theme, 'light')
assert.equal(run({ search: '?theme=blue', saved: 'neon' }).theme, 'light')
// 4. storage blocked (private window): still light, no error
assert.equal(run({ storageThrows: true }).theme, 'light')

console.log('theme tests passed')
