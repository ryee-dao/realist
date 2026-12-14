// Run with: node src/lib/recordLine.test.mjs   (Node 22.18+ strips the TypeScript types; the hook below lets
// recordLine.ts import its neighbours without the .ts extension, as Vite does)
import assert from 'node:assert/strict'
import { register } from 'node:module'
register('data:text/javascript,' + encodeURIComponent(
  'export async function resolve(s, c, next) { try { return await next(s, c) } catch (e) { if (s.startsWith(".") && !/\\.[a-z]+$/.test(s)) return next(s + ".ts", c); throw e } }'))
const { basedOn, recordLine, recordsCompared, sqftDiffers } = await import('./recordLine.ts')

const cmp = (listing, record, differ) => ({ facts: listing, estimate: { compare: { listing, record, differ } } })

// no comparison on the card (no estimate): not checked, never "no record"
assert.deepEqual(recordLine({ facts: { beds: 3 } }), { state: 'unchecked' })
assert.deepEqual(recordLine({ facts: { beds: 3 }, estimate: { kind: 'model', value: 1 } }), { state: 'unchecked' })
// every figure the same
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1188 }, { beds: '3', baths: '1', sqft: 1188 }, [])), { state: 'match' })
// a difference: every field the record holds is listed, the differing one marked
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 3, sqft: 1504 }, { beds: '3', baths: '1', sqft: 1420 }, ['baths'])).parts,
  [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'differ' }, { text: '1,420 sq ft', kind: 'differ' }])
// the record's lower bath count is only the half bath it leaves out
assert.equal(recordLine(cmp({ beds: 3, baths: 1.5 }, { beds: '3', baths: '1' }, [])).parts[1].kind, 'half')
// fields the record lacks
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 2, sqft: 1320 }, { sqft: 1320 }, [])).parts,
  [{ text: '1,320 sq ft', kind: 'same' }, { text: 'beds and baths not recorded', kind: 'none' }])
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 2 }, { baths: '2' }, [])).parts,
  [{ text: '2 ba', kind: 'same' }, { text: 'beds not recorded', kind: 'none' }])
// floor area: any difference is marked, whether or not the engine's 25% rule lists it (that rule only makes the
// estimate rough)
const area = (l, r, differ = []) => recordLine(cmp({ beds: 3, baths: 1, sqft: l }, { beds: '3', baths: '1', sqft: r }, differ))
assert.deepEqual(area(1500, 1500), { state: 'match' })
assert.deepEqual(area(1504, 1500).parts, [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'same' }, { text: '1,500 sq ft', kind: 'differ' }])
assert.equal(area(1504, 2100, ['sqft']).parts[2].kind, 'differ')
assert.equal(area(1200, 1188).parts[2].kind, 'differ')
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1 }, { beds: '3', baths: '1', sqft: 1500 }, [])).parts[2], { text: '1,500 sq ft', kind: 'record' })
assert.equal(sqftDiffers({ listing: { sqft: 1504 }, record: { sqft: 1500 }, differ: [] }), true)
assert.equal(sqftDiffers({ listing: { sqft: 1500 }, record: { sqft: 1500 }, differ: [] }), false)
assert.equal(sqftDiffers({ listing: {}, record: { sqft: 1500 }, differ: [] }), false)
// a type difference adds the record's type
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1188, type: 'Condo' }, { beds: '3', baths: '1', sqft: 1188, type: 'Single Family' }, ['type'])).parts,
  [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'same' }, { text: '1,188 sq ft', kind: 'same' }, { text: 'single family', kind: 'differ' }])

// baths: a half bath only when the listing's count has a fraction and the record holds its whole part
const bath = (l, r) => { const x = recordLine(cmp({ beds: 3, baths: l, sqft: 1000 }, { beds: '3', baths: r, sqft: 1000 }, [])); return x.state === 'match' ? 'same' : x.parts[1].kind }
assert.equal(bath(2.5, '2'), 'half')
assert.equal(bath(1.5, '2'), 'same')          // the engine counts these as agreeing: no half-bath claim
assert.equal(bath(4, '3+'), 'same')           // the record caps its count at "3+"
assert.equal(bath(3, '3+'), 'same')
assert.equal(bath(3.5, '3+'), 'same')
// a figure the listing does not state is printed as the record's, and the line never reads as a match
const noBaths = recordLine(cmp({ beds: 3, sqft: 1000 }, { beds: '3', baths: '1', sqft: 1000 }, []))
assert.equal(noBaths.state, 'list')
assert.deepEqual(noBaths.parts[1], { text: '1 ba', kind: 'record' })
assert.equal(recordLine(cmp({ baths: 1, sqft: 1000 }, { beds: '3', baths: '1', sqft: 1000 }, [])).parts[0].kind, 'record')
assert.equal(recordLine(cmp({ beds: 3, baths: 1 }, { beds: '3', baths: '1', sqft: 1000 }, [])).parts[2].kind, 'record')
// every recorded figure stated by the listing and agreeing
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 4, sqft: 1000 }, { beds: '3', baths: '3+', sqft: 1000 }, [])), { state: 'match' })

// a city where no card carries a comparison says so once, above the list; one with any keeps the line on every row
assert.equal(recordsCompared([{ facts: {} }, { facts: {}, estimate: { kind: 'model', value: 1 } }]), false)
assert.equal(recordsCompared([]), false)
assert.equal(recordsCompared([{ facts: {} }, cmp({ beds: 3 }, { beds: '3' }, [])]), true)

// the estimate's note: it is always built from the city record, so any floor-area difference is said, as on the record line
const est = (listing, record, differ) => ({ kind: 'model', value: 1, compare: { listing, record, differ } })
assert.equal(basedOn(est({ sqft: 1504, beds: 3 }, { sqft: 1500, beds: '3' }, [])), 'Based on the city record: 3 bd, 1,500 sq ft')
assert.equal(basedOn(est({ sqft: 2000, beds: 3 }, { sqft: 1500, beds: '3' }, ['sqft'])), 'Based on the city record: 3 bd, 1,500 sq ft')
assert.equal(basedOn(est({ sqft: 1500, beds: 3 }, { sqft: 1500, beds: '3' }, [])), null)
assert.equal(basedOn(est({ beds: 4 }, { beds: '3', sqft: 1500 }, ['beds'])), 'Based on the city record: 3 bd, 1,500 sq ft')
assert.equal(basedOn({ kind: 'model', value: 1 }), null)

console.log('recordLine tests passed')
