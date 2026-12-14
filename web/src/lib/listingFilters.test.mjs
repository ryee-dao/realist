// Run with: node src/lib/listingFilters.test.mjs   (Node 22.18+ strips the TypeScript types; the hook lets
// listingFilters.ts import its neighbours without the .ts extension, as Vite does)
import assert from 'node:assert/strict'
import { register } from 'node:module'
register('data:text/javascript,' + encodeURIComponent(
  'export async function resolve(s, c, next) { try { return await next(s, c) } catch (e) { if (s.startsWith(".") && !/\\.[a-z]+$/.test(s)) return next(s + ".ts", c); throw e } }'))
const { cityToday, daysBetween, DEFAULTS, hashFor, listedAgo, pinLabel, readFilters } = await import('./listingFilters.ts')

// 1. filters in the hash: defaults are left out, so a plain page has a plain link, and a link reads back the same
assert.deepEqual(readFilters('#/philadelphia/listings'), DEFAULTS)
assert.equal(hashFor(DEFAULTS, '#/philadelphia/listings?sort=new&page=1'), '#/philadelphia/listings')
const f = { ...DEFAULTS, min: '200000', beds: '3', sort: 'plo', page: '2', home: 'abc123', watch: '1' }
const h = hashFor(f, '#/philadelphia/listings')
assert.equal(h, '#/philadelphia/listings?min=200000&beds=3&sort=plo&page=2&home=abc123&watch=1')
assert.deepEqual(readFilters(h), f)
// the area-rank filter: '1' to '4' mean that fifth or better; an old letter link (tier=A) reads as Any
assert.equal(readFilters('#/philadelphia/listings?tier=A').tier, '')
assert.equal(readFilters('#/philadelphia/listings?tier=S').tier, '')
assert.equal(readFilters('#/philadelphia/listings?tier=5').tier, '')
assert.equal(readFilters('#/philadelphia/listings?tier=2').tier, '2')
assert.equal(readFilters('#/philadelphia/listings?tier=1').tier, '1')

// 2. area keys hold "|", spaces and "&": kept encoded, one comma-joined list, read back to the same keys
const areas = 'Grays%20Ferry%7C,Montclair%20%26%20Piedmont%20Pines%20%C2%B7%20Oakland%7C'
const withAreas = readFilters(`#/alameda/listings?areas=${areas}&beds=2`)
assert.equal(withAreas.areas, areas)
assert.equal(withAreas.beds, '2')
assert.equal(hashFor(withAreas, '#/alameda/listings'), `#/alameda/listings?beds=2&areas=${areas}`)
// a key written unencoded in a hand-made link is normalised, duplicates dropped
assert.equal(readFilters('#/philadelphia/listings?areas=Olney|,Olney|').areas, 'Olney%7C')

// 3. old and bad values: the old "Most under estimate" sort opens as "Below range first"; an unknown range filter is off
assert.equal(readFilters('#/philadelphia/listings?sort=gap').sort, 'below')
assert.equal(readFilters('#/philadelphia/listings?est=cheap').est, '')
assert.equal(readFilters('#/philadelphia/listings?est=under').est, 'under')

// 4. "Listed …": whole days in the city's own calendar
assert.equal(listedAgo(0), 'today')
assert.equal(listedAgo(-1), 'today')                 // a publisher's date a day ahead of the city's
assert.equal(listedAgo(1), 'yesterday')
assert.equal(listedAgo(2), '2 days ago')
assert.equal(listedAgo(59), '59 days ago')
assert.equal(listedAgo(60), '2 months ago')
assert.equal(daysBetween('2026-12-09', '2026-12-09'), 0)
assert.equal(daysBetween('2026-12-09', '2026-12-08'), 1)
assert.equal(daysBetween('2026-03-09', '2026-03-07'), 2)   // across the spring clock change
assert.equal(daysBetween('2026-11-02', '2026-10-31'), 2)   // across the autumn one
assert.equal(daysBetween('2027-01-01', '2026-12-31'), 1)
// the city's day, not the visitor's or UTC's: 04:30 UTC on Dec 9 is still Dec 8 in Philadelphia and San Francisco
const early = new Date('2026-12-09T04:30:00Z')
assert.equal(cityToday('America/New_York', early), '2026-12-08')
assert.equal(cityToday('America/Los_Angeles', early), '2026-12-08')
assert.equal(cityToday('America/New_York', new Date('2026-12-09T05:00:00Z')), '2026-12-09')   // midnight in Philadelphia
assert.equal(cityToday('America/Los_Angeles', new Date('2026-12-09T07:59:00Z')), '2026-12-08')
assert.equal(cityToday('America/Los_Angeles', new Date('2026-12-09T08:00:00Z')), '2026-12-09')
assert.equal(listedAgo(daysBetween(cityToday('America/Chicago', early), '2026-12-08')), 'today')

// 5. map pins: short prices, never "$1000K"
assert.equal(pinLabel(245_400), '$245K')
assert.equal(pinLabel(400), '$1K')
assert.equal(pinLabel(994_400), '$994K')
assert.equal(pinLabel(999_000), '$1M')
assert.equal(pinLabel(1_250_000), '$1.3M')
assert.equal(pinLabel(9_960_000), '$10M')
assert.equal(pinLabel(12_400_000), '$12M')
console.log('listing filter tests passed')
