// Run with: node src/lib/format.test.mjs   (Node 22.18+ strips the TypeScript types in format.ts)
import assert from 'node:assert/strict'
import { andList, compact, dateLabel, monthLabel, num, pct, timeAgo, usd, usdCompact } from './format.ts'

// 1. missing values read as a dash, zero as zero
for (const f of [num, usd, usdCompact, compact, pct]) assert.equal(f(null), '–')
assert.equal(usd(0), '$0')
assert.equal(usdCompact(0), '$0')
assert.equal(pct(0), '0.0%')

// 2. compact money: thousands as K, millions as M, never "$1000K" just under a million
assert.equal(usdCompact(9_999), '$9,999')
assert.equal(usdCompact(10_000), '$10K')
assert.equal(usdCompact(245_400), '$245K')
assert.equal(usdCompact(999_499), '$999K')
assert.equal(usdCompact(999_500), '$1M')
assert.equal(usdCompact(999_999), '$1M')
assert.equal(usdCompact(1_000_000), '$1M')
assert.equal(usdCompact(1_234_567), '$1.23M')
assert.equal(usdCompact(12_340_000), '$12.3M')
assert.equal(compact(999_700), '1M')
assert.equal(compact(25_000), '25K')
assert.equal(compact(1_250_000), '1.3M')

// 3. signed percentages use a true minus
assert.equal(pct(4.26), '+4.3%')
assert.equal(pct(-3.2), '−3.2%')

// 4. dates as words
assert.equal(monthLabel('2026-01'), 'Jan 2026')
assert.equal(dateLabel('2026-12-09'), 'Dec 9, 2026')

// 5. "Last run …": whole units, singular where it is one
const ago = (ms) => new Date(Date.now() - ms).toISOString()
assert.equal(timeAgo(ago(30_000)), '1 min ago')
assert.equal(timeAgo(ago(5 * 60_000)), '5 min ago')
assert.equal(timeAgo(ago(70 * 60_000)), '1 hour ago')
assert.equal(timeAgo(ago(3 * 3600_000)), '3 hours ago')
assert.equal(timeAgo(ago(3 * 86400_000)), '3 days ago')
assert.equal(timeAgo(new Date(Date.now() + 60_000).toISOString()), '0 min ago')   // a clock slightly behind the server
console.log('format tests passed')

// a list in words: a comma before "and" from three items on
assert.equal(andList([]), '')
assert.equal(andList(['beds']), 'beds')
assert.equal(andList(['beds', 'baths']), 'beds and baths')
assert.equal(andList(['beds', 'baths', 'floor area']), 'beds, baths, and floor area')
