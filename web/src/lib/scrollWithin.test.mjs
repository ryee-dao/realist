// Run with: node src/lib/scrollWithin.test.mjs   (Node 22.18+ strips the TypeScript types)
import assert from 'node:assert/strict'
const { scrollTopFor } = await import('./scrollWithin.ts')

// a 300px box of 46px rows, 102 rows: 4692px of content, so scrollTop runs 0..4392
const max = 102 * 46 - 300
const row = (i) => ({ top: i * 46, height: 46 })

// 1. a row already in view: the box does not move
assert.equal(scrollTopFor({ top: 0, height: 300 }, row(2), max), 0)
assert.equal(scrollTopFor({ top: 460, height: 300 }, row(11), max), 460)

// 2. a row below the view: just far enough that its bottom is at the box's bottom (plus the fade's padding)
assert.equal(scrollTopFor({ top: 0, height: 300 }, row(20), max), 20 * 46 + 46 - 300)
assert.equal(scrollTopFor({ top: 0, height: 300 }, row(20), max, { bottom: 44 }), 20 * 46 + 46 + 44 - 300)

// 3. a row above the view: its top at the box's top
assert.equal(scrollTopFor({ top: 2000, height: 300 }, row(10), max), 460)
assert.equal(scrollTopFor({ top: 2000, height: 300 }, row(10), max, { top: 8 }), 452)

// 4. clamped to the box's range: never below 0, never past the end
assert.equal(scrollTopFor({ top: 100, height: 300 }, row(0), max, { top: 8 }), 0)
assert.equal(scrollTopFor({ top: 0, height: 300 }, row(101), max, { bottom: 44 }), max)

// 5. a row partly in view at the bottom edge counts as out of view
assert.equal(scrollTopFor({ top: 0, height: 300 }, row(6), max), 6 * 46 + 46 - 300)

// 6. a row taller than the box: its top wins over its bottom when it starts above the view
assert.equal(scrollTopFor({ top: 500, height: 300 }, { top: 400, height: 600 }, max), 400)

console.log('scroll-within tests passed')
