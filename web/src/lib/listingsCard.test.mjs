// Run with: node src/lib/listingsCard.test.mjs   (Node 22.18+ strips the TypeScript types in listingsCard.ts)
import assert from 'node:assert/strict'
import { countChange, hasListingFigures, monthName, monthYear, newShare, pointsChange, sharePct } from './listingsCard.ts'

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

// newly listed as a share of those for sale: none where either is missing, none for sale, or new exceeds for sale
assert.equal(newShare({ active: 244, newListings: 40 }), 40 / 244)
assert.equal(newShare({ active: 2, newListings: 2 }), 1)
assert.equal(newShare({ active: 5, newListings: 6 }), null)
assert.equal(newShare({ active: null, newListings: 6 }), null)
assert.equal(newShare({ active: 3, newListings: null }), null)
assert.equal(newShare({ active: 0, newListings: 0 }), null)

assert.equal(sharePct(40 / 244), '16%')
assert.equal(sharePct(0.004), '<1%')
assert.equal(sharePct(0.996), '>99%')
assert.equal(sharePct(1), '100%')
assert.equal(sharePct(0), '0%')

const base = { month: '2026-10', coverage: 100, activeYoY: null, newListingsYoY: null, listPrice: null, listPriceYoY: null, priceCutShareYoY: null }
assert.equal(hasListingFigures(null), false)
assert.equal(hasListingFigures({ ...base, active: null, newListings: null, priceCutShare: null }), false)
assert.equal(hasListingFigures({ ...base, active: 3, newListings: null, priceCutShare: null }), true)

console.log('listingsCard: all assertions passed')
