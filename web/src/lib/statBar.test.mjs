// Run with: node src/lib/statBar.test.mjs   (Node 22.18+ strips the TypeScript types in statBar.ts)
import assert from 'node:assert/strict'
import { barStep, barColour } from './statBar.ts'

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

console.log('statBar: ok')
