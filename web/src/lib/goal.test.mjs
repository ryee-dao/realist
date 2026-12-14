// Run with: node src/lib/goal.test.mjs   (Node 22.18+ strips the TypeScript types; the hook below lets goal.ts import
// its neighbours without the .ts extension, as Vite does)
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { register } from 'node:module'
register('data:text/javascript,' + encodeURIComponent(
  'export async function resolve(s, c, next) { try { return await next(s, c) } catch (e) { if (s.startsWith(".") && !/\\.[a-z]+$/.test(s)) return next(s + ".ts", c); throw e } }'))
const G = await import('./goal.ts')
const { activityPercentiles, gradedYield, noIncidentData, percentiles, rankPool, shrunkGrowth } = await import('./grades.ts')

const DATA = new URL('../../public/data/', import.meta.url)
const cities = JSON.parse(readFileSync(new URL('index.json', DATA), 'utf8')).cities
const areasOf = (id) => JSON.parse(readFileSync(new URL(`${id}/areas.json`, DATA), 'utf8')).areas

// ---- Find areas' ranking as it was written in pages/Screener.tsx before it moved to lib/goal.ts, kept here as the
// reference the shared code must match exactly ----
const IDS = ['yield', 'growth5', 'growth1', 'price', 'activity', 'crime', 'property']
function refRaw(a, f) {
  switch (f) {
    case 'yield': return gradedYield(a)
    case 'growth5': return a.change5y
    case 'growth1': return a.medianYoY
    case 'price': return a.median12 == null ? null : -a.median12
    case 'activity': return a.sales12
    case 'crime': return a.violentRate == null ? null : -a.violentRate
    case 'property': return a.propertyRate == null ? null : -a.propertyRate
  }
}
function refPool(areas, max, dmin, incPool) {
  const list = areas.filter((a) => a.median12 != null && a.median12 <= max && a.sales12 >= dmin && !(incPool && noIncidentData(a)))
  const pc = IDS.map((id) => id === 'activity'
    ? activityPercentiles(list, (a) => a.key, (a) => a.sales12, [(a) => a.listings?.active ?? null, (a) => a.listings?.newListings ?? null])
    : percentiles(list, (a) => a.key, (a) => refRaw(a, id)))
  const g5i = IDS.indexOf('growth5'), g1i = IDS.indexOf('growth1')
  for (const a of list) {
    const p5 = pc[g5i].get(a.key), p1 = pc[g1i].get(a.key)
    if (p5 != null) pc[g5i].set(a.key, shrunkGrowth(p5, a.change5yWeight))
    if (p1 != null) pc[g1i].set(a.key, shrunkGrowth(p1, a.change1yWeight))
  }
  return list.map((a) => ({ area: a, key: a.key, pctl: Object.fromEntries(IDS.flatMap((id, i) => (pc[i].has(a.key) ? [[id, pc[i].get(a.key)]] : []))) }))
}
function refOffered(city, areas, incPool) {
  const partial = (city.context.incidentTowns?.length ?? 0) > 0
  const hasYield = areas.some((a) => a.yield != null)
  return (f) => f === 'property' ? city.context.propertyRate != null && (!partial || incPool)
    : f === 'crime' ? city.context.violentRate != null && (!partial || incPool) : f === 'yield' ? !city.context.yieldOff && hasYield
    : f === 'activity' ? !city.countsNotVolume : true
}
const REF_PRESETS = {
  rental: { yield: 5, growth5: 1, growth1: 0, price: 1, activity: 2, crime: 1, property: 1 },
  hold: { yield: 1, growth5: 4, growth1: 0, price: 0, activity: 2, crime: 1, property: 1 },
  home: { yield: 0, growth5: 2, growth1: 0, price: 2, activity: 1, crime: 3, property: 2 },
  balanced: { yield: 2, growth5: 2, growth1: 0, price: 2, activity: 2, crime: 2, property: 1 },
}

// 1. the presets did not change in the move
assert.deepEqual(Object.fromEntries(G.PRESETS.map((p) => [p.id, p.w])), REF_PRESETS)
assert.equal(G.PRESETS_NO_INC.find((p) => p.id === 'rental').w.yield, 3)
assert.equal(G.PRESETS_NO_INC.find((p) => p.id === 'hold').w.growth5, 3)

// 2. for every city, every goal, a custom weighting, the pool options and must-haves: the shared ranking is Find areas'
const custom = { yield: 0, growth5: 5, growth1: 2, price: 3, activity: 0, crime: 1, property: 4 }
let compared = 0
for (const city of cities) {
  const areas = areasOf(city.id)
  for (const incPool of [false, true]) {
    const scope = G.goalScope(city, areas, incPool)
    const off = refOffered(city, areas, incPool)
    for (const f of IDS) assert.equal(scope.offered(f), off(f), `${city.id} ${f} offered`)
    const noInc = !off('crime') && !off('property')
    assert.equal(scope.presets, noInc ? G.PRESETS_NO_INC : G.PRESETS)
    for (const [max, min] of [[Infinity, 30], [400000, 12], [Infinity, 120]]) {
      const pool = G.goalPool(areas, { max, minSales: min, incPool })
      const ref = refPool(areas, max, min, incPool)
      assert.deepEqual(pool.map((r) => [r.key, r.pctl]), ref.map((r) => [r.key, r.pctl]))
      for (const w of [...scope.presets.map((p) => p.w), custom]) {
        const ew = Object.fromEntries(IDS.map((id) => [id, off(id) ? w[id] : 0]))
        assert.deepEqual(G.effectiveWeights(w, scope.offered), ew)
        for (const must of [[], ['growth5'].filter(off)]) {
          assert.deepEqual(G.goalRank(pool, ew, must), rankPool(ref, IDS, ew, must))
          compared++
        }
      }
    }
  }
  // New listings' fifths: Find areas' default view (min sales 30, no price limit, all areas, no must-haves)
  for (const p of G.goalScope(city, areas).presets) {
    const ref = rankPool(refPool(areas, Infinity, 30, false), IDS, Object.fromEntries(IDS.map((id) => [id, refOffered(city, areas, false)(id) ? p.w[id] : 0])))
    assert.deepEqual([...G.goalFifths(city, areas, p.w)], ref.ranked.map((r) => [r.key, r.fifth]), `${city.id} ${p.id}`)
    assert.equal(G.goalPoolSize(city, areas, p.w), ref.ranked.length, `${city.id} ${p.id}`)
  }
}
assert.ok(compared > 100)

// 3. San Francisco does not offer activity; Alameda County's all-areas view offers no incidents and uses rebalanced goals
const sf = cities.find((c) => c.id === 'san-francisco'), ala = cities.find((c) => c.id === 'alameda')
assert.equal(G.goalScope(sf, areasOf('san-francisco')).offered('activity'), false)
assert.equal(G.goalScope(ala, areasOf('alameda')).presets, G.PRESETS_NO_INC)
assert.equal(G.goalScope(ala, areasOf('alameda'), true).offered('crime'), false)       // no violent figures published
assert.equal(G.goalScope(ala, areasOf('alameda'), true).offered('property'), true)

// 3b. Norfolk ranks on its incident rates as the other cities do: both weights offered with the full goals, every rated
// district in (rough grades included, on the engine's shrunk rate), and the 1-year incident change never used
// (its districts are never marked: crimeTrend 'flat' everywhere)
const nfk = cities.find((c) => c.id === 'norfolk')
if (nfk) {
  const nAreas = areasOf('norfolk'), nScope = G.goalScope(nfk, nAreas)
  assert.equal(nScope.offered('crime'), true)
  assert.equal(nScope.offered('property'), true)
  assert.equal(nScope.presets, G.PRESETS)
  const nPool = G.goalPool(nAreas)
  assert.equal(nPool.filter((r) => r.pctl.crime != null).length, nPool.filter((r) => r.area.violentRate != null).length)
  const home = G.PRESETS.find((p) => p.id === 'home').w
  const order = (w) => G.goalRank(nPool, G.effectiveWeights(w, nScope.offered)).ranked.map((r) => r.key).join()
  assert.notEqual(order(home), order({ ...home, crime: 0, property: 0 }))                   // the incident weights move the rank
  const flipped = nAreas.map((a) => ({ ...a, crimeTrend: 'up', crimeYoY: 99 }))             // the trend plays no part
  assert.equal(G.goalRank(G.goalPool(flipped), G.effectiveWeights(home, nScope.offered)).ranked.map((r) => r.key).join(), order(home))
}

// 4. the saved choice: kept as written, read back, and rejected when it does not read as weights
const mem = () => { const m = new Map(); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), m } }
{
  const s = mem()
  assert.equal(G.readGoal(s), null)
  G.writeGoal({ preset: 'home', w: REF_PRESETS.home }, s)
  assert.deepEqual(JSON.parse(s.m.get(G.GOAL_KEY)), { preset: 'home', w: REF_PRESETS.home })   // the goal and weights only
  assert.deepEqual(G.readGoal(s), { preset: 'home', w: REF_PRESETS.home })
  G.writeGoal({ preset: 'custom', w: custom }, s)
  assert.deepEqual(G.readGoal(s), { preset: 'custom', w: custom })
  // a goal saved where incidents are not offered (Alameda County) is the same goal
  const noIncRental = G.PRESETS_NO_INC.find((p) => p.id === 'rental').w
  G.writeGoal({ preset: 'rental', w: noIncRental }, s)
  assert.deepEqual(G.readGoal(s), { preset: 'rental', w: noIncRental })
  // a goal name with weights that are not its own reads as Custom
  s.setItem(G.GOAL_KEY, JSON.stringify({ preset: 'home', w: custom }))
  assert.equal(G.readGoal(s).preset, 'custom')
  for (const bad of ['nope', '{}', JSON.stringify({ preset: 'home' }), JSON.stringify({ preset: 'x', w: { ...custom, yield: 6 } }),
    JSON.stringify({ preset: 'x', w: { ...custom, yield: 1.5 } }), JSON.stringify({ preset: 'x', w: Object.fromEntries(IDS.map((id) => [id, 0])) })]) {
    s.setItem(G.GOAL_KEY, bad)
    assert.equal(G.readGoal(s), null, bad)
  }
  // storage that throws (a private window) just forgets
  const broken = { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') } }
  assert.equal(G.readGoal(broken), null)
  G.writeGoal({ preset: 'home', w: REF_PRESETS.home }, broken)
  assert.equal(G.readGoal(null), null)
}

// 5. the goal a page opens on: a ?w= link first, then the saved goal (with this page's weights for it), then the first goal
{
  assert.deepEqual(G.startGoal(G.PRESETS, null, null), { preset: 'rental', w: REF_PRESETS.rental })
  assert.deepEqual(G.startGoal(G.PRESETS, null, { preset: 'home', w: REF_PRESETS.home }), { preset: 'home', w: REF_PRESETS.home })
  assert.deepEqual(G.startGoal(G.PRESETS_NO_INC, null, { preset: 'rental', w: REF_PRESETS.rental }), { preset: 'rental', w: { ...REF_PRESETS.rental, yield: 3 } })
  assert.deepEqual(G.startGoal(G.PRESETS, null, { preset: 'rental', w: { ...REF_PRESETS.rental, yield: 3 } }), { preset: 'rental', w: REF_PRESETS.rental })
  assert.deepEqual(G.startGoal(G.PRESETS, null, { preset: 'custom', w: custom }), { preset: 'custom', w: custom })
  const seed = G.parseWeights('0,0,2,2,1,3,2')                // a link with the Homebuyer weights
  assert.deepEqual(G.startGoal(G.PRESETS, seed, { preset: 'custom', w: custom }), { preset: 'home', w: REF_PRESETS.home })
  assert.equal(G.startGoal(G.PRESETS, G.parseWeights('5,0,1,1,2,1'), null).preset, 'custom')   // an old six-number link
}

// 6. the hover text names the goal, and stays a rank
assert.match(G.goalFifthTip(2, 102, 'Homebuyer', 'Philadelphia'), /^Upper fifth of 102 Philadelphia areas for Homebuyer: /)
assert.match(G.goalFifthTip(1, 48, 'Custom', 'Norfolk'), /for your custom weights: /)
assert.match(G.goalFifthTip(5, 102, 'Rental income', 'Philadelphia'), /The rank is not a rating of the area\.$/)
for (const word of [/\bsafe\b/i, /\bunsafe\b/i, /\bgood\b/i, /\bbad\b/i]) assert.doesNotMatch(G.goalFifthTip(1, 77, 'Balanced', 'Chicago'), word)
assert.equal(G.goalFifthTip(1, 48, 'Custom', 'Norfolk'), "Top fifth of 48 Norfolk areas for your custom weights: this area's rank on the measures weighted for that goal. The rank is not a rating of the area.")

console.log(`goal tests passed (${compared} rankings compared with Find areas' own)`)
