// Run with: node src/lib/headline.test.mjs   (Node 22.18+ strips the TypeScript types in headline.ts)
import assert from 'node:assert/strict'
import { headlineOf, plainHeadline, typeLabel } from './headline.ts'

// the plain headline: beds, else floor area, then the home type (homeType wins over type); "Home for sale" last
assert.equal(plainHeadline({ facts: { beds: 3, homeType: 'Row house', sqft: 1368 } }), '3-bed row house')
assert.equal(plainHeadline({ facts: { beds: 3 } }), '3-bed home')
assert.equal(plainHeadline({ facts: { sqft: 1368, type: 'Single family' } }), '1,368 sq ft single-family home')
// a type that is an adjective takes "home", so the headline is not a fragment; noun types stay as they are
assert.equal(plainHeadline({ facts: { beds: 3, homeType: 'Single family' } }), '3-bed single-family home')
assert.equal(plainHeadline({ facts: { beds: 8, homeType: 'Multi-family' } }), '8-bed multi-family home')
assert.equal(plainHeadline({ facts: { homeType: 'Single family' } }), 'Single-family home')
assert.equal(plainHeadline({ facts: { beds: 2, homeType: 'Co-op' } }), '2-bed co-op')
assert.equal(plainHeadline({ facts: { sqft: 1368 } }), '1,368 sq ft home')
assert.equal(plainHeadline({ facts: { homeType: 'Condo' } }), 'Condo')
assert.equal(plainHeadline({ facts: {} }), 'Home for sale')
assert.equal(plainHeadline({ facts: { beds: 3, type: 'Single family', homeType: 'Townhouse' } }), '3-bed townhouse')
// no bed count is read into a zero (a lot, or a studio the listing does not call one)
assert.equal(plainHeadline({ facts: { beds: 0, homeType: 'Condo' } }), 'Condo')

// a written headline, when the engine publishes one, wins
assert.equal(headlineOf({ headline: 'Three units, sold as-is', facts: { beds: 3 } }), 'Three units, sold as-is')
assert.equal(headlineOf({ facts: { beds: 3 } }), '3-bed home')

// the type the facts line shows: the listing's words, but unusual homes are named plainly
assert.equal(typeLabel({ homeType: 'Single family', type: 'Townhouse' }), 'Single family')
assert.equal(typeLabel({ type: 'Manufactured Home' }), 'Manufactured home')
assert.equal(typeLabel({ type: 'Manufactured Mobile' }), 'Manufactured home')
assert.equal(typeLabel({ type: 'Manufactured In Park' }), 'Manufactured home in a park')
assert.equal(typeLabel({ homeType: 'Condo', type: 'Manufactured In Park' }), 'Manufactured home in a park')   // never "Condo"
assert.equal(typeLabel({ homeType: 'Other' }), 'Other type')
assert.equal(typeLabel({ type: 'Other' }), 'Other type')
assert.equal(typeLabel({}), 'Type not given')
assert.equal(plainHeadline({ facts: { beds: 2, homeType: 'Condo', type: 'Manufactured In Park' } }), '2-bed manufactured home in a park')

console.log('headline tests passed')
