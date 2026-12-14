// Run with: node src/lib/listingsCard.test.mjs   (Node 22.18+ strips the TypeScript types in listingsCard.ts)
import assert from 'node:assert/strict'
import { countChange, hasListingFigures, isThin, monthName, monthYear, pointsChange, sharePct, withCaveat } from './listingsCard.ts'

assert.equal(monthName('2026-10'), 'October')
assert.equal(monthYear('2026-01'), 'January 2026')

// a count's change: whole percent, up or down, "same" when it rounds to nothing
assert.equal(countChange(16.6), 'Up 17% in a year')
assert.equal(countChange(-34.3), 'Down 34% in a year')
assert.equal(countChange(0.4), 'No change in a year')
assert.equal(countChange(null), null)

// a share's change in percentage points, one decimal
assert.equal(pointsChange(1.4), 'Up 1.4 points in a year')
assert.equal(pointsChange(-0.2), 'Down 0.2 points in a year')
assert.equal(pointsChange(1), 'Up 1 point in a year')
assert.equal(pointsChange(0.02), 'No change in a year')
assert.equal(pointsChange(undefined), null)

// a figure is rounded once, here, from the engine's unrounded value: a true 4.46% is "Up 4%", never 5% via 4.5
assert.equal(countChange(4.4643), 'Up 4% in a year')
assert.equal(sharePct(0.325), '33%')
assert.equal(sharePct(0.3246), '32%')

assert.equal(sharePct(40 / 244), '16%')
assert.equal(sharePct(0.004), '<1%')
assert.equal(sharePct(0.996), '>99%')
assert.equal(sharePct(1), '100%')
assert.equal(sharePct(0), '0%')
// the price-cut share comes as a percent (0-100): the card divides by 100 and rounds it the same way
assert.equal(sharePct(0.4 / 100), '<1%')
assert.equal(sharePct(99.6 / 100), '>99%')
assert.equal(sharePct(23.5 / 100), '24%')

const base = { month: '2026-10', coverage: 100, activeYoY: null, newListingsYoY: null, listPrice: null, listPriceYoY: null, priceCutShareYoY: null, newShare: null }
assert.equal(hasListingFigures(null), false)
assert.equal(hasListingFigures({ ...base, active: null, newListings: null, priceCutShare: null }), false)
assert.equal(hasListingFigures({ ...base, active: 3, newListings: null, priceCutShare: null }), true)

// figures on few homes are shown, marked a small sample
assert.equal(isThin({ ...base, active: 9, newListings: 3, priceCutShare: null, thin: ['newShare'] }, 'newShare'), true)
assert.equal(isThin({ ...base, active: 9, newListings: 3, priceCutShare: null, thin: ['newShare'] }, 'activeYoY'), false)
assert.equal(isThin({ ...base, active: 90, newListings: 3, priceCutShare: null }, 'newShare'), false)
assert.equal(withCaveat('Up 67% in a year', true), 'Up 67% in a year (small sample)')
assert.equal(withCaveat('Up 67% in a year', false), 'Up 67% in a year')
assert.equal(withCaveat(null, true), null)

console.log('listingsCard: all assertions passed')
