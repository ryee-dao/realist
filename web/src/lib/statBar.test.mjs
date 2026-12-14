// Run with: node src/lib/statBar.test.mjs   (Node 22.18+ strips the TypeScript types in statBar.ts)
import assert from 'node:assert/strict'
import { barStep, barColour, barLabel } from './statBar.ts'

// steps: 20-point bands of the percentile, as gradeOf; no percentile, no step
assert.equal(barStep(null), null)
assert.equal(barStep(5), 1)
assert.equal(barStep(19.9), 1)
assert.equal(barStep(20), 2)
assert.equal(barStep(50), 3)
assert.equal(barStep(79.9), 4)
assert.equal(barStep(85), 5)

// colour: one neutral blue where no direction is better (position shows in the fill length), green to red where one is
assert.equal(barColour(5, null), 'var(--price-3)')
assert.equal(barColour(1, null), 'var(--price-3)')
assert.equal(barColour(5, 'up'), 'var(--inc-1)')     // high and higher is better: green
assert.equal(barColour(1, 'up'), 'var(--inc-5)')
assert.equal(barColour(5, 'down'), 'var(--inc-5)')   // high and lower is better: red
assert.equal(barColour(1, 'down'), 'var(--inc-1)')
assert.equal(barColour(3, 'up'), 'var(--inc-3)')

// text alternative: position in plain words, the legend's favourable wording where a direction is better, then the
// caveat shown beside the figure ("small sample") and why
assert.equal(barLabel({ pctl: null, better: 'up' }), null)
assert.equal(barLabel({ pctl: 65, better: null, pool: "Norfolk's districts" }), "Higher than 65% of Norfolk's districts.")
assert.ok(!/favourable|middle/.test(barLabel({ pctl: 90, better: null })))
assert.equal(barLabel({ pctl: 85, better: 'down', pool: "Norfolk's districts" }), "Higher than 85% of Norfolk's districts, less favourable.")
assert.equal(barLabel({ pctl: 85, better: 'up' }), "Higher than 85% of the city's areas, more favourable.")
assert.equal(barLabel({ pctl: 50, better: 'up' }), "Higher than 50% of the city's areas, near the middle.")
assert.equal(barLabel({ pctl: 10, better: 'down', roughWhy: 'Rough grade: small area, only 4 incidents' }),
  "Higher than 10% of the city's areas, more favourable. Rough grade: small area, only 4 incidents.")
assert.equal(barLabel({ pctl: 10, better: 'down', caveat: 'small sample', roughWhy: 'Rough grade: small area, only 4 incidents' }),
  "Higher than 10% of the city's areas, more favourable. Small sample. Rough grade: small area, only 4 incidents.")
assert.equal(barLabel({ pctl: 70, better: null, caveat: 'small sample' }), "Higher than 70% of the city's areas. Small sample.")
assert.equal(barLabel({ pctl: 52, better: 'up', caveat: 'rough', roughWhy: 'Rough grade: one year is too short to be sure' }),
  "Higher than 52% of the city's areas, near the middle. Rough grade: one year is too short to be sure.")
assert.equal(barLabel({ pctl: 99.6, better: null }), "Higher than 99% of the city's areas.")   // never "100%"
for (const p of [5, 50, 95]) for (const b of ['up', 'down', null]) assert.ok(!/\b(safe|unsafe|good|bad)\b/i.test(barLabel({ pctl: p, better: b })))

console.log('statBar: ok')
