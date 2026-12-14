// Run with: node src/lib/sameProps.test.mjs   (Node 22.18+ strips the TypeScript types in sameProps.ts)
import assert from 'node:assert/strict'
import { sameExcept } from './sameProps.ts'

const same = sameExcept(['onHover'])
const tip = (f) => `Top fifth for ${f}`
const base = { n: 5, tip, onHover: () => {} }

// a fresh handler alone does not draw the row again
assert.equal(same(base, { ...base, onHover: () => {} }), true)
// a new tip function (the goal's name changed, the fifths did not) does
assert.equal(same(base, { ...base, tip: (f) => `Top fifth for ${f}, renamed` }), false)
// as does any other changed prop, or one added or taken away
assert.equal(same(base, { ...base, n: 6 }), false)
assert.equal(same(base, { ...base, extra: 1 }), false)
const { n, ...noN } = base
assert.equal(same(base, noN), false)
console.log('sameProps: ok')
