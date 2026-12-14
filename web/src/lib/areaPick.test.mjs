// Run with: node src/lib/areaPick.test.mjs   (Node 22.18+ strips the TypeScript types)
// Saved areas ("Your areas"): kept per city in this browser, carried to New listings as its watchlist filter.
import assert from 'node:assert/strict'

const store = new Map()
globalThis.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) }
const { areasFromParam, areasParam, byAreaName, firstByName, listingsHref, readWatch, toggled } = await import('./areaPick.ts')

// 1. starring adds at the end; starring again removes; order of the rest is kept
assert.deepEqual(toggled([], 'Olney|'), ['Olney|'])
assert.deepEqual(toggled(['Olney|'], 'Logan|'), ['Olney|', 'Logan|'])
assert.deepEqual(toggled(['Olney|', 'Logan|', 'Tioga|'], 'Logan|'), ['Olney|', 'Tioga|'])

// 2. stored per city; nothing stored, or junk, reads as none; non-strings are dropped
assert.deepEqual(readWatch('philadelphia'), [])
store.set('realist-watchlist:philadelphia', JSON.stringify(['Olney|', 3, 'Logan|']))
assert.deepEqual(readWatch('philadelphia'), ['Olney|', 'Logan|'])
assert.deepEqual(readWatch('nyc'), [])
store.set('realist-watchlist:nyc', '{not json')
assert.deepEqual(readWatch('nyc'), [])
store.set('realist-watchlist:nyc', '"a string"')
assert.deepEqual(readWatch('nyc'), [])

// 3. "Their listings →" opens New listings with the watchlist filter on
assert.equal(listingsHref('philadelphia', [], { watch: true }), '#/philadelphia/listings?watch=1')
assert.equal(listingsHref('philadelphia', []), '#/philadelphia/listings')
const keys = ['Richmond|', 'Fishtown - Lower Kensington|', 'A,B|']
assert.deepEqual(areasFromParam(areasParam(keys)), keys)
assert.equal(listingsHref('nyc', ['Astoria|Queens'], { watch: true }), '#/nyc/listings?areas=Astoria%7CQueens&watch=1')

// the area menu's order (components/AreaPicker.tsx) and the Neighborhoods page's opening area, the menu's first entry
const towns = [{ name: 'Olney' }, { name: 'academy Gardens' }, { name: 'Bella Vista' }, { name: 'Ward 10' }, { name: 'Ward 2' }]
assert.deepEqual([...towns].sort(byAreaName).map((a) => a.name), ['academy Gardens', 'Bella Vista', 'Olney', 'Ward 10', 'Ward 2'])
assert.equal(firstByName(towns)?.name, 'academy Gardens')
assert.equal(firstByName([]), null)
assert.equal(towns[0].name, 'Olney')   // the list itself is left in its order

console.log('saved-areas tests passed')
