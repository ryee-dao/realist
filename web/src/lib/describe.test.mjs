// Run with: node src/lib/describe.test.mjs   (Node 22.18+ strips the TypeScript types in describe.ts)
import assert from 'node:assert/strict'
import { cleanMatches, formatDescription, isShouting, toneDown } from './describe.ts'

const at = (text, phrase, signal = 'x') => { const i = text.indexOf(phrase); return { signal, label: signal, start: i, end: i + phrase.length } }
const plain = (blocks) => blocks.map((b) => b.pieces.map((p) => p.text).join(''))
const hits = (blocks) => blocks.flatMap((b) => b.pieces.filter((p) => p.match).map((p) => p.text))

// 1. every highlight lands on exactly its phrase, whatever the formatting does around it
{
  const text = 'Sold   as-is.  Needs   TLC\n\nGreat  roof.'
  const ms = [at(text, 'as-is', 'as_is'), at(text, 'Needs   TLC', 'needs_work')]
  const out = formatDescription(text, ms)
  assert.deepEqual(plain(out), ['Sold as-is. Needs TLC', 'Great roof.'])   // spaces collapsed, real break kept
  assert.deepEqual(hits(out), ['as-is', 'Needs TLC'])
  assert.equal(out[0].pieces.find((p) => p.match).match.signal, 'as_is')
}

// 2. a wall of text is split at sentence ends, never inside a highlight, and no text is lost
{
  const s = (i) => `Sentence number ${i} talks about the kitchen and the yard in some detail here. `
  const text = Array.from({ length: 16 }, (_, i) => s(i)).join('') + 'The home is sold as-is by the owner.'
  const out = formatDescription(text, [at(text, 'sold as-is')])
  assert.ok(out.length >= 3, 'split into several paragraphs')
  assert.equal(plain(out).join(' '), text.replace(/\s+/g, ' ').trim())
  assert.deepEqual(hits(out), ['sold as-is'])
  for (const p of plain(out).slice(0, -1)) assert.ok(p.length >= 260 && /[.!?]$/.test(p))
}

// 3. bullet runs become list items without their markers; a lone dash is not a list
{
  const text = 'Features: • New roof • Updated kitchen • Cash only offers'
  const out = formatDescription(text, [at(text, 'New roof'), at(text, 'Cash only')])
  assert.deepEqual(out.map((b) => b.kind), ['p', 'li', 'li', 'li'])
  assert.deepEqual(plain(out), ['Features:', 'New roof', 'Updated kitchen', 'Cash only offers'])
  assert.deepEqual(hits(out), ['New roof', 'Cash only'])
  assert.deepEqual(formatDescription('Three beds - two baths.').map((b) => b.kind), ['p'])
}

// 4. shouting sentences are toned down; acronyms, numbers and normal sentences are left alone
{
  assert.ok(isShouting('WELCOME HOME TO THIS STUNNING RENOVATION!'))
  assert.ok(!isShouting('New HVAC and FHA ok.'))
  assert.equal(toneDown('WELCOME HOME, NEW HVAC AND A CMX-2 LOT!', true), 'Welcome home, new HVAC and a CMX-2 lot!')
  const text = 'WELCOME HOME TO THIS STUNNING RENOVATION, SOLD AS-IS! Call for details.'
  const out = formatDescription(text, [at(text, 'AS-IS', 'as_is')])
  assert.deepEqual(plain(out), ['Welcome home to this stunning renovation, sold as-is! Call for details.'])
  assert.deepEqual(hits(out), ['as-is'])
  assert.equal(out[0].pieces.find((p) => p.match).match.start, text.indexOf('AS-IS'))   // offsets unchanged
}

// 5. trailing boilerplate goes only when it is the very end and carries no highlight
{
  const text = 'Big yard. Cash only. Information deemed reliable but not guaranteed.'
  assert.deepEqual(plain(formatDescription(text)), ['Big yard. Cash only.'])
  const kept = 'Big yard. Information deemed reliable but not guaranteed, sold as-is.'
  assert.deepEqual(plain(formatDescription(kept, [at(kept, 'as-is')])), [kept])
  assert.deepEqual(plain(formatDescription('Information deemed reliable but not guaranteed.')), ['Information deemed reliable but not guaranteed.'])
}

// 5b. a sentence glued to the one before gets its space back (display only; offsets unchanged)
{
  const text = 'Close to shops.The home is sold as-is.'
  const out = formatDescription(text, [at(text, 'as-is')])
  assert.deepEqual(plain(out), ['Close to shops. The home is sold as-is.'])
  assert.equal(out[0].pieces.find((p) => p.match).match.start, text.indexOf('as-is'))
}

// 6. bad offsets are ignored, overlaps keep the first, astral characters are counted as the browser counts them
{
  const text = 'Nice 🏡 home, as-is.'
  const ms = cleanMatches(text, [{ signal: 'a', label: 'a', start: 50, end: 60 }, at(text, 'as-is'), { ...at(text, 's-i'), signal: 'b' }])
  assert.deepEqual(ms.map((m) => m.signal), ['x'])
  assert.deepEqual(hits(formatDescription(text, ms)), ['as-is'])
  assert.deepEqual(formatDescription('   '), [])
}

console.log('describe: all tests passed')
