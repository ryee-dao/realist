// Run with: node src/lib/recordLine.test.mjs   (Node 22.18+ strips the TypeScript types in recordLine.ts)
import assert from 'node:assert/strict'
import { recordLine, recordsCompared } from './recordLine.ts'

const cmp = (listing, record, differ) => ({ facts: listing, estimate: { compare: { listing, record, differ } } })

// no comparison on the card (no estimate): not checked, never "no record"
assert.deepEqual(recordLine({ facts: { beds: 3 } }), { state: 'unchecked' })
assert.deepEqual(recordLine({ facts: { beds: 3 }, estimate: { kind: 'model', value: 1 } }), { state: 'unchecked' })
// every figure the same
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1188 }, { beds: '3', baths: '1', sqft: 1188 }, [])), { state: 'match' })
// a difference: every field the record holds is listed, the differing one marked
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 3, sqft: 1504 }, { beds: '3', baths: '1', sqft: 1420 }, ['baths'])).parts,
  [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'differ' }, { text: '1,420 sq ft', kind: 'same' }])
// the record's lower bath count is only the half bath it leaves out
assert.equal(recordLine(cmp({ beds: 3, baths: 1.5 }, { beds: '3', baths: '1' }, [])).parts[1].kind, 'half')
// fields the record lacks
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 2, sqft: 1320 }, { sqft: 1320 }, [])).parts,
  [{ text: '1,320 sq ft', kind: 'same' }, { text: 'beds and baths not recorded', kind: 'none' }])
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 2 }, { baths: '2' }, [])).parts,
  [{ text: '2 ba', kind: 'same' }, { text: 'beds not recorded', kind: 'none' }])
// a floor area under the mismatch rule is not marked, but it is printed, so the line is a list, not a match
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1200 }, { beds: '3', baths: '1', sqft: 1188 }, [])).parts,
  [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'same' }, { text: '1,188 sq ft', kind: 'same' }])
// a type difference adds the record's type
assert.deepEqual(recordLine(cmp({ beds: 3, baths: 1, sqft: 1188, type: 'Condo' }, { beds: '3', baths: '1', sqft: 1188, type: 'Single Family' }, ['type'])).parts,
  [{ text: '3 bd', kind: 'same' }, { text: '1 ba', kind: 'same' }, { text: '1,188 sq ft', kind: 'same' }, { text: 'single family', kind: 'differ' }])

// a city where no card carries a comparison says so once, above the list; one with any keeps the line on every row
assert.equal(recordsCompared([{ facts: {} }, { facts: {}, estimate: { kind: 'model', value: 1 } }]), false)
assert.equal(recordsCompared([]), false)
assert.equal(recordsCompared([{ facts: {} }, cmp({ beds: 3 }, { beds: '3' }, [])]), true)

console.log('recordLine tests passed')
