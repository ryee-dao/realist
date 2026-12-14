// Run with: node src/lib/areaName.test.mjs   (Node 22.18+ strips the TypeScript types)
// Alameda area names show a comma where the data has a middle dot; keys and every other value stay as they are.
import assert from 'node:assert/strict'
const { areaLabel, findArea, withAreaLabels } = await import('./areaName.ts')

assert.equal(areaLabel('Rockridge · Oakland'), 'Rockridge, Oakland')
assert.equal(areaLabel('Montclair & Piedmont Pines · Oakland'), 'Montclair & Piedmont Pines, Oakland')
assert.equal(areaLabel('North Livermore'), 'North Livermore')
assert.equal(areaLabel('ZIP 19125'), 'ZIP 19125')

const areas = { areas: [{ key: 'Oakland 94618|', name: 'Rockridge · Oakland', group: 'Oakland' }, { key: 'Dublin 94568|', name: 'Dublin', group: '' }] }
withAreaLabels('alameda/areas.json', areas)
assert.deepEqual(areas.areas.map((a) => a.name), ['Rockridge, Oakland', 'Dublin'])
assert.equal(areas.areas[0].key, 'Oakland 94618|')

// sorting by the shown name stays alphabetical
const sorted = ['Rockridge · Oakland', 'Adams Point · Oakland', 'Dublin'].map(areaLabel).sort((a, b) => a.localeCompare(b))
assert.deepEqual(sorted, ['Adams Point, Oakland', 'Dublin', 'Rockridge, Oakland'])

const cards = { cards: [{ area: { key: 'k', name: 'Rockridge · Oakland' } }, { area: null }, {}] }
withAreaLabels('alameda/listing-cards.json', cards)
assert.equal(cards.cards[0].area.name, 'Rockridge, Oakland')

// other files, and other values with a middle dot, are untouched
const other = { reason: 'merged · 2 sites', areas: [{ name: 'A · B' }] }
withAreaLabels('alameda/listings-intake.json', other)
assert.deepEqual(other, { reason: 'merged · 2 sites', areas: [{ name: 'A · B' }] })
// a ?area= link opens its area by key, by the name as shown, or by the old dotted name (links made before the comma)
const shown = [{ key: 'Oakland 94618|', name: 'Rockridge, Oakland' }, { key: 'Dublin 94568|', name: 'Dublin' }]
assert.equal(findArea(shown, 'Oakland 94618|'), shown[0])
assert.equal(findArea(shown, 'Rockridge, Oakland'), shown[0])
assert.equal(findArea(shown, 'Rockridge · Oakland'), shown[0])
assert.equal(findArea(shown, 'rockridge · oakland'), shown[0])
assert.equal(findArea(shown, 'dublin'), shown[1])
assert.equal(findArea(shown, 'Nowhere'), null)
assert.equal(findArea(shown, null), null)
// a key wins over a name that happens to match another area
assert.equal(findArea([{ key: 'Dublin', name: 'Dublin East' }, { key: 'x', name: 'Dublin' }], 'Dublin').key, 'Dublin')
console.log('areaName ok')
