// Run with: node src/lib/reasons.test.mjs   (Node 22.18+ strips the TypeScript types in reasons.ts)
import assert from 'node:assert/strict'
import { photoReason, summaryReason } from './reasons.ts'

// 1. older card files (no field) and unknown codes keep the texts the cards always showed
assert.deepEqual(summaryReason(undefined), { text: 'No summary', pending: true })
assert.deepEqual(summaryReason('something-new'), { text: 'No summary', pending: true })
assert.deepEqual(photoReason(undefined), { text: 'Photo analysis not run yet', pending: true })
assert.deepEqual(photoReason(null), { text: 'Photo analysis not run yet', pending: true })

// 2. waiting for a run: a "not run yet" line, no tip
assert.deepEqual(summaryReason('pending'), { text: 'Not summarised yet', pending: true })
assert.deepEqual(photoReason('pending'), { text: 'Photo analysis not run yet', pending: true })

// 3. every permanent engine code has its own short line (engine/listing_cards.py SUMMARY_NONE, listing_analysis PHOTO_NONE)
for (const code of ['removed', 'none', 'short', 'old', 'empty', 'checks']) {
  const r = summaryReason(code)
  assert.equal(r.pending, false, code)
  if (code !== 'empty') assert.ok(r.text.split(' ').length <= 8, code)
}
for (const code of ['none', 'few', 'old', 'robots']) {
  const r = photoReason(code)
  assert.equal(r.pending, false, code)
  assert.ok(r.text.split(' ').length <= 7, code)
}

// the owner's words for a listing whose description text we do not have; the tip says it is our data, not the listing
assert.equal(summaryReason('none').text, 'No listing description')
assert.equal(summaryReason('none').tip, 'We have no description text for this listing.')

// read, nothing kept: a neutral fact about what the reader did, shown as a result (not a gap), never a verdict
assert.deepEqual(summaryReason('empty'), { text: 'The AI reader found no facts in the listing description beyond those on this card.',
  tip: 'The reader keeps only facts about this home or sale that are not already on the card.', result: true, pending: false })
assert.doesNotMatch(summaryReason('empty').text, /noteworthy|generic|useful|nothing material/i)
assert.equal(summaryReason('checks').text, 'Not summarised yet')
assert.ok(!summaryReason('checks').result && !summaryReason('none').result)

// 4. neutral words only: no site named, no blame, nothing about editing
const all = [...['removed', 'none', 'short', 'old', 'empty', 'checks'].map(summaryReason),
  ...['none', 'few', 'old', 'robots'].map(photoReason)].flatMap((r) => [r.text, r.tip ?? ''])
for (const t of all) {
  assert.doesNotMatch(t, /movoto|trulia|mlslistings|zillow|redfin|edited|staged|blocked|refus|fault/i, t)
}
console.log('reasons: ok')
