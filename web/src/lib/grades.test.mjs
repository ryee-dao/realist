// Run with: node src/lib/grades.test.mjs   (Node 22.18+ strips the TypeScript types in grades.ts)
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { activityPercentiles, areaStandings, change5Range, CHANGE_RANGE, gradeShown, growth1Sure, growthSure, GROWTH_SURE, NA, whyNA, shrunkGrowth, changeClear, geoMean, gradedYield, gradeOf, incidentChange, incidentMuted, changeMapShown, whyThin, LISTED_SHARE, percentiles, priceWhy, priceWhyMuted, rankPool, robustness, fifthOf, fifthsForSorted, FIFTH_WORDS, FIFTH_MIN_POOL, violentGraded, yieldNotes, propertyGraded, weightLink, gradeHollow, hollowTip, gradeTip, PROPERTY_DEF, propertyHead, incidentsWord, FLAT_LINE, buyerLevel, BUYER_TIP, BUYER_LABEL } from './grades.ts'

const F = ['yield', 'growth1', 'growth5', 'price', 'activity', 'crime']

// 1. ties share a percentile, nothing hits 0 or 100
{
  const items = [1, 2, 2, 3].map((v, i) => ({ k: `a${i}`, v }))
  const p = percentiles(items, (x) => x.k, (x) => x.v)
  assert.equal(p.get('a1'), p.get('a2'))
  assert.equal(p.get('a0'), 12.5)
  assert.equal(p.get('a1'), 50)
  assert.equal(p.get('a3'), 87.5)
  const flat = percentiles([{ k: 'x', v: 5 }, { k: 'y', v: 5 }], (x) => x.k, (x) => x.v)
  assert.equal(flat.get('x'), 50)
  // order of input does not matter for ties
  const rev = percentiles([...items].reverse(), (x) => x.k, (x) => x.v)
  assert.deepEqual([...rev.entries()].sort(), [...p.entries()].sort())
  console.log('ties:', Object.fromEntries(p))
}

// 2. the X / Y example: arithmetic prefers X, geometric prefers Y, "must" on incidents hides X
{
  const w = { yield: 5, growth1: 1, growth5: 1, price: 2, activity: 2, crime: 5 }
  const X = { yield: 95, growth1: 70, growth5: 70, price: 90, activity: 70, crime: 30 }
  const Y = Object.fromEntries(F.map((f) => [f, 65]))
  const arith = (p) => F.reduce((t, f) => t + p[f] * w[f], 0) / F.reduce((t, f) => t + w[f], 0)
  const geo = (p) => geoMean(F.map((f) => ({ p: p[f], w: w[f] })))
  console.log(`X/Y arithmetic ${arith(X).toFixed(1)} vs ${arith(Y).toFixed(1)}; geometric ${geo(X).toFixed(1)} vs ${geo(Y).toFixed(1)}`)
  assert.ok(arith(X) > arith(Y))
  assert.ok(geo(X) < geo(Y))
  const rows = [{ key: 'X', pctl: X }, { key: 'Y', pctl: Y }]
  const r = rankPool(rows, F, w)
  assert.equal(r.ranked[0].key, 'Y')
  const m = rankPool(rows, F, w, ['crime'])
  assert.deepEqual(m.ranked.map((x) => x.key), ['Y'])
  assert.deepEqual(m.hidden, [{ key: 'X', reasons: ['crime'] }])
}

// 3. no guard: the top-scoring area weak on a factor weighted 4+ keeps its fifth and is flagged heavyWeak
{
  const w = { yield: 5, growth1: 0, growth5: 0, price: 0, activity: 0, crime: 4 }
  const rows = Array.from({ length: 10 }, (_, i) => ({ key: `r${i}`, pctl: { yield: 60 - i * 5, crime: 60 } }))
  rows[0].pctl = { yield: 99.9, crime: 39 }     // best score, but D on a weight-4 factor
  const r = rankPool(rows, F, w)
  const top = r.ranked[0]
  assert.equal(top.key, 'r0')
  assert.equal(top.fifth, 1); assert.ok(top.heavyWeak); assert.equal('demoted' in top, false)
  assert.ok(!r.ranked[1].heavyWeak)
  // missing data: counted at 50, marked incomplete, its fifth left as its rank gives it
  const rows2 = [{ key: 'm', pctl: { yield: 99 } }, ...Array.from({ length: 9 }, (_, i) => ({ key: `n${i}`, pctl: { yield: 50 - i, crime: 50 } }))]
  const r2 = rankPool(rows2, F, { ...w, crime: 1 })
  const m = r2.ranked.find((x) => x.key === 'm')
  assert.deepEqual(m.incomplete, ['crime'])
  assert.equal(m.rank, 1); assert.equal(m.fifth, 1)
  // > 40% of weight missing: left out
  const r3 = rankPool([{ key: 'z', pctl: { yield: 99 } }], F, { ...w, crime: 5 })
  assert.equal(r3.ranked.length, 0)
}

// 4. fifths: five equal groups by rank; equal scores share the first one's (better) fifth; a pool under five gets no
// words (components/Fifths.tsx), the maths still returns a fifth
{
  assert.equal(fifthOf(0, 102), 1); assert.equal(fifthOf(19, 102), 1); assert.equal(fifthOf(20, 102), 2)
  assert.equal(fifthOf(40, 102), 3); assert.equal(fifthOf(101, 102), 5); assert.equal(fifthOf(0, 1), 5)
  assert.deepEqual([0, 1, 2].map((i) => fifthOf(i, 3)), [2, 4, 5])
  assert.deepEqual(fifthsForSorted([90, 80, 80, 70, 60, 50, 40, 30, 20, 10]), [1, 1, 1, 2, 3, 3, 4, 4, 5, 5])
  assert.deepEqual(fifthsForSorted([90, 90, 80, 70, 60, 50, 40, 30, 20, 10]).slice(0, 3), [1, 1, 2])   // the second 90 is also fifth 1
  assert.deepEqual(fifthsForSorted([10, 10, 10, 10, 10]), [1, 1, 1, 1, 1])
  assert.deepEqual(fifthsForSorted([]), [])
  for (let n = 1; n <= 120; n++) {
    const f = Array.from({ length: n }, (_, i) => fifthOf(i, n))
    assert.ok(f.every((x, i) => x >= 1 && x <= 5 && (i === 0 || x >= f[i - 1])))
    if (n >= 5) for (const k of [1, 2, 3, 4, 5]) assert.ok(Math.abs(f.filter((x) => x === k).length - n / 5) < 1, `${n} ${k}`)
  }
  assert.deepEqual(FIFTH_WORDS, { 1: 'top fifth', 2: 'upper fifth', 3: 'middle fifth', 4: 'lower fifth', 5: 'bottom fifth' })
  assert.equal(FIFTH_MIN_POOL, 5)
}

// 5. grades
assert.equal(gradeOf(80), 'A'); assert.equal(gradeOf(39.9), 'D'); assert.equal(gradeOf(19), 'E')

// 6. real data: Philadelphia, incidents weight 5: every area's fifth follows its rank; heavyWeak marks exactly the
// areas below WEAK_BELOW on yield or incidents (both weighted 5)
{
  const raw = {
    yield: (a) => a.yield, growth1: (a) => a.priceGrowth1 ?? a.medianYoY, growth5: (a) => a.priceGrowth5 ?? a.change5y,
    price: (a) => (a.median12 == null ? null : -a.median12), activity: (a) => a.sales12,
    crime: (a) => (a.violentRate == null || a.propertyRate == null ? null : -(a.violentRate * 3 + a.propertyRate)),
  }
  const data = JSON.parse(readFileSync(new URL('../../public/data/philadelphia/areas.json', import.meta.url)))
  const pool = data.areas.filter((a) => a.median12 != null && a.sales12 >= 30)
  const pc = Object.fromEntries(F.map((f) => [f, percentiles(pool, (a) => a.key, raw[f])]))
  const rows = pool.map((a) => ({ key: a.key, pctl: Object.fromEntries(F.filter((f) => pc[f].has(a.key)).map((f) => [f, pc[f].get(a.key)])) }))
  const w = { yield: 5, growth1: 1, growth5: 1, price: 1, activity: 2, crime: 5 }
  const r = rankPool(rows, F, w)
  const byKey = new Map(rows.map((x) => [x.key, x]))
  const name = new Map(pool.map((a) => [a.key, a.name]))
  const s = r.ranked.filter((x) => x.fifth === 1)
  console.log(`Philadelphia, w=5,1,1,1,2,5: ${r.ranked.length} ranked, top fifth: ${s.length}, of them weak on a heavy measure:`,
    s.filter((x) => x.heavyWeak).map((x) => name.get(x.key)).join(', ') || 'none')
  const sc = r.ranked.map((x) => x.score)
  for (const x of r.ranked) {
    assert.equal(x.fifth, fifthOf(sc.indexOf(x.score), r.ranked.length))
    const p = byKey.get(x.key).pctl
    assert.equal(x.heavyWeak, (p.yield ?? 100) < 40 || (p.crime ?? 100) < 40)
  }
  const m = rankPool(rows, F, w, ['crime'])
  console.log(`  with must on incidents: ${m.ranked.length} ranked, ${m.hidden.length} hidden`)
  const t0 = performance.now()
  const rb = robustness(rows, F, w)
  const top = r.ranked.slice(0, 3).map((x) => { const q = rb.get(x.key); return `${name.get(x.key)} #${x.rank}: ranks ${q.lo}–${q.hi}, top 10 in ${Math.round(q.top10 * 100)}%` })
  console.log(`  robustness (${Math.round(performance.now() - t0)} ms):`, top.join('; '))
  // stable between calls
  assert.deepEqual(robustness(rows, F, w).get(r.ranked[0].key), rb.get(r.ranked[0].key))
}

// 7. "Active market" composite: sales dominate, listings a minor part, no listings = sales alone
{
  assert.equal(LISTED_SHARE, 0.25)
  const items = [
    { k: 'a', sold: 100, active: 1, fresh: 1 },     // most sales, fewest listings
    { k: 'b', sold: 90, active: 50, fresh: 50 },
    { k: 'c', sold: 10, active: 99, fresh: 99 },    // fewest sales, most listings
    { k: 'd', sold: 50, active: null, fresh: null },// no listing figures
  ]
  const p = activityPercentiles(items, (x) => x.k, (x) => x.sold, [(x) => x.active, (x) => x.fresh])
  console.log('activity composite:', Object.fromEntries(p))
  // listings cannot lift the area with the fewest sales above the busiest ones
  assert.ok(p.get('c') < p.get('a') && p.get('c') < p.get('b'))
  // no listing figures: ranked on sales alone, still has a percentile (not incomplete)
  assert.ok(p.get('d') != null)
  // with a 3/4 sales weight, blend values: a 0.75*87.5+0.25*16.7, b 0.75*62.5+0.25*50, c 0.75*12.5+0.25*83.3, d 37.5
  const raw = { a: 0.75 * 87.5 + 0.25 * (100 / 6), b: 0.75 * 62.5 + 0.25 * 50, c: 0.75 * 12.5 + 0.25 * (500 / 6), d: 37.5 }
  const order = Object.keys(raw).sort((x, y) => raw[x] - raw[y])
  assert.deepEqual([...p.entries()].sort((x, y) => x[1] - y[1]).map((e) => e[0]), order)
}

// 8. Philadelphia, default weights (Rental income): top fifth before (sales only) vs after (sales + listings)
{
  const data = JSON.parse(readFileSync(new URL('../../public/data/philadelphia/areas.json', import.meta.url)))
  const pool = data.areas.filter((a) => a.median12 != null && a.sales12 >= 30)
  const raw = {
    yield: (a) => a.yield, growth1: (a) => a.priceGrowth1 ?? a.medianYoY, growth5: (a) => a.priceGrowth5 ?? a.change5y,
    price: (a) => (a.median12 == null ? null : -a.median12), activity: (a) => a.sales12,
    crime: (a) => (a.violentRate == null || a.propertyRate == null ? null : -(a.violentRate * 3 + a.propertyRate)),
  }
  const build = (withListings) => {
    const pc = Object.fromEntries(F.map((f) => [f, f === 'activity' && withListings
      ? activityPercentiles(pool, (a) => a.key, (a) => a.sales12, [(a) => a.listings?.active ?? null, (a) => a.listings?.newListings ?? null])
      : percentiles(pool, (a) => a.key, raw[f])]))
    return pool.map((a) => ({ key: a.key, pctl: Object.fromEntries(F.filter((f) => pc[f].has(a.key)).map((f) => [f, pc[f].get(a.key)])) }))
  }
  const w = { yield: 5, growth1: 1, growth5: 1, price: 1, activity: 2, crime: 1 }
  const name = new Map(pool.map((a) => [a.key, a.name]))
  const before = rankPool(build(false), F, w).ranked, after = rankPool(build(true), F, w).ranked
  const fmt = (r) => r.filter((x) => x.fifth === 1).slice(0, 10).map((x) => `${name.get(x.key)} ${x.score}`).join(', ')
  console.log(`Philadelphia default weights, ${pool.filter((a) => a.listings).length}/${pool.length} areas with listing figures`)
  console.log('  top fifth before (first 10):', fmt(before))
  console.log('  top fifth after (first 10): ', fmt(after))
  const rb = new Map(before.map((x) => [x.key, x.rank]))
  const moves = after.map((x) => Math.abs(x.rank - rb.get(x.key)))
  const fifthMoves = after.filter((x) => before.find((y) => y.key === x.key).fifth !== x.fifth).length
  console.log(`  rank change: median ${moves.sort((a, b) => a - b)[moves.length >> 1]}, max ${Math.max(...moves)}; ${fifthMoves} of ${after.length} areas changed fifth`)
}

// 9. a 1-yr change is "clear" only when its likely range is all one side of zero; flagged yields are not graded
{
  assert.equal(changeClear({ medianYoY: 6, medianYoYLow: 1.2, medianYoYHigh: 11 }), 'up')
  assert.equal(changeClear({ medianYoY: -6, medianYoYLow: -11, medianYoYHigh: -0.5 }), 'down')
  assert.equal(changeClear({ medianYoY: 6, medianYoYLow: -3, medianYoYHigh: 15 }), 'unclear')
  assert.equal(changeClear({ medianYoY: null }), null)
  assert.equal(CHANGE_RANGE({ medianYoY: 6, medianYoYLow: -3, medianYoYHigh: 15 }), 'Likely −3% to +15%. Too few sales to tell.')
  assert.equal(gradedYield({ yield: 12, under50kShare: 21 }), null)
  assert.equal(gradedYield({ yield: 12, under50kShare: 20 }), 12)
  assert.equal(yieldNotes({ yield: 5, under50kShare: 0, apartmentShare: 51 }).length, 1)
}

// 10. the Areas page's per-measure percentiles; a measure with no figure gets none
{
  const mk = (key, v, extra = {}) => ({ key, change5y: v, sales12: v, yield: v, violentRate: -v, ...extra })
  const areas = Array.from({ length: 20 }, (_, i) => mk(`a${i}`, i + 1, { medianYoY: (i * 37) % 11 - 5 }))
  areas.push({ key: 'thin', change5y: null, sales12: 3, yield: null, violentRate: 1 })
  const st = areaStandings(areas)
  assert.ok(st.get('a19').pctl.violentRate != null)        // violent incidents get their own grade
  const gap = areaStandings([...areas, { key: 'nogrowth', change5y: null, sales12: 99, yield: 99, violentRate: 1 }])
  assert.equal(gap.get('nogrowth').pctl.change5y, undefined)
}

// 10b. a noisy 5-yr change is pulled toward the middle by its weight (engine change5yWeight), not dropped
{
  assert.equal(shrunkGrowth(90, 0.5), 70)
  assert.equal(shrunkGrowth(10, 0.25), 40)
  assert.equal(shrunkGrowth(90, 0), 50)
  assert.equal(shrunkGrowth(90, undefined), 90)            // data with no weight is taken at face value
  const mk = (key, v, w, extra = {}) => ({ key, change5y: v, change5yWeight: w, sales12: 50, yield: 5, violentRate: 1, ...extra })
  // 'thinlow' has the lowest change but a weight of 0.1, so its growth part sits near 50; 'surelow' (weight 1) stays low
  const areas = [mk('surelow', -40, 1), mk('thinlow', -41, 0.1), ...Array.from({ length: 18 }, (_, i) => mk(`m${i}`, i, 1))]
  const st = areaStandings(areas)
  const raw = 2.5                                           // the lowest of 20: percentile (1 − 0.5) / 20
  assert.equal(st.get('thinlow').pctl.change5y, Math.round((50 + 0.1 * (raw - 50)) * 10) / 10)
  assert.equal(st.get('surelow').pctl.change5y, 7.5)
  assert.equal(growthSure({ change5y: 3, change5yWeight: GROWTH_SURE }), true)
  assert.equal(growthSure({ change5y: 3, change5yWeight: 0.69 }), false)
  assert.equal(growthSure({ change5y: null, change5yWeight: 1 }), false)
  assert.equal(change5Range({ change5yLow: -33.2, change5yHigh: 12.6 }), '−33% to +13%')
  assert.equal(change5Range({ change5yLow: null, change5yHigh: 4 }), null)
}

// 10c. the 1-year change is graded on its shrunk percentile; thin figures read N/A with the count behind them
{
  const mk = (key, g1, w1, extra = {}) => ({ key, change5y: 5, change5yWeight: 1, medianYoY: g1, change1yWeight: w1, change1ySales: 30, change5ySales: 40, sales12: 50, yield: 5, violentRate: 1, violentCount: 80, violentExpected: 90, ...extra })
  const areas = [mk('sure', 30, 0.9), mk('thin', 31, 0.1), ...Array.from({ length: 18 }, (_, i) => mk(`m${i}`, i, 0.9))]
  const st = areaStandings(areas)
  assert.equal(st.get('sure').pctl.change1y, Math.round((50 + 0.9 * (92.5 - 50)) * 10) / 10)
  assert.equal(st.get('thin').pctl.change1y, Math.round((50 + 0.1 * (97.5 - 50)) * 10) / 10)
  assert.equal(growth1Sure(mk('x', 3, GROWTH_SURE)), true)
  assert.equal(growth1Sure(mk('x', 3, 0.69)), false)
  assert.equal(growth1Sure(mk('x', null, 1)), false)
  assert.equal(NA, 'N/A')
  assert.equal(gradeShown(mk('x', 3, 0.5), 'change1y'), false)
  assert.equal(gradeShown(mk('x', 3, 0.5), 'sales12'), true)
  assert.equal(whyNA(mk('x', 3, 0.5), 'change1y'), 'Only 30 sales, too few to grade')
  assert.equal(whyNA(mk('x', 3, 0.5, { change5yWeight: 0.2 }), 'change5y'), 'Only 40 sales, too few to grade')
  assert.equal(whyNA(mk('x', 3, 0.9), 'change1y'), null)
  assert.equal(whyNA(mk('x', 3, 0.5, { violentCount: 41 }), 'violentRate'), null)                    // large area: solid on a low count
  assert.equal(whyNA(mk('x', 3, 0.5, { violentCount: 4, violentExpected: 12 }), 'violentRate'), 'Small area, only 4 incidents')
  assert.equal(whyNA(mk('x', 3, 0.5, { change1ySales: 1200 }), 'change1y', true), 'Areas differ by no more than chance in a year')
}

// 11. incident and price-change wording
{
  // solid where the own count OR the count expected at the city rate (the area's size) reaches 50
  assert.equal(violentGraded({ violentCount: 10, violentExpected: 49.9 }), false)  // small area, few incidents: rough
  assert.equal(violentGraded({ violentCount: 10, violentExpected: 50 }), true)
  assert.equal(violentGraded({ violentCount: 32, violentExpected: 120 }), true)    // a large area with a low count: solid
  assert.equal(violentGraded({ violentCount: 173, violentExpected: 42 }), true)    // a small area with many: solid
  assert.equal(violentGraded({ violentCount: 50, violentExpected: 20 }), true)
  // older data with no expected count: the own count alone, as before
  assert.equal(violentGraded({ violentCount: 49 }), false)
  assert.equal(violentGraded({ violentCount: 50 }), true)
  assert.equal(incidentChange({ crimeTrend: 'flat', crimeChange: 6.2 }), '+6.2%')     // always the number
  assert.equal(incidentChange({ crimeTrend: 'down', crimeChange: -18.4 }), '−18.4%')
  assert.equal(incidentChange({ crimeTrend: 'flat', crimeChange: 0 }), '0.0%')
  assert.equal(incidentChange({ crimeTrend: 'flat', crimeChange: null }), null)
  assert.equal(incidentMuted({ crimeTrend: 'flat' }), true)
  assert.equal(incidentMuted({ crimeTrend: 'up' }), false)
  // a city marking no area up or down: every area neutral (muted), and no change map
  assert.equal(changeMapShown({ crimeAreaTrend: false }), false)
  assert.equal(changeMapShown({}), true)
  assert.equal(changeMapShown({ crimeAreaTrend: null }), true)
  assert.equal(whyThin({ crimeChangeFewest: 7 }, 'crime'), 'Only 7 incidents, too few to tell')
  assert.equal(whyThin({ change1ySales: 1234 }, 'change1y'), 'Only 1,234 sales, too few to tell')
  assert.equal(whyThin({ residents: 999 }, 'rate'), 'Only 999 residents, too few for a rate')
  assert.equal(whyThin({}, 'change5y'), null)
  assert.equal(priceWhy('few', 12), 'Too few sales to tell')
  assert.equal(priceWhy('mix', 12), 'Mostly different homes selling')
  assert.equal(priceWhy('similar', -4), 'Similar homes, lower price')
  assert.equal(priceWhy('similar', null), null)
  assert.equal(priceWhyMuted('mix'), true)
  assert.equal(priceWhyMuted('similar'), false)
}

// 12. property incidents: graded from the city's floor, N/A below with the count, fewer grades higher
{
  assert.equal(propertyGraded({ propertyCount: 40, propertyExpected: 149.9, propertyMin: 150 }), false)
  assert.equal(propertyGraded({ propertyCount: 40, propertyExpected: 150, propertyMin: 150 }), true)
  assert.equal(propertyGraded({ propertyCount: 5, propertyExpected: 20, propertyMin: 20 }), true)     // each city its own floor
  assert.equal(propertyGraded({ propertyCount: 40, propertyExpected: 300, propertyMin: 150 }), true)   // large area, low count: solid
  assert.equal(propertyGraded({ propertyCount: 155, propertyExpected: 100, propertyMin: 150 }), true)  // small area, many: solid
  assert.equal(propertyGraded({ propertyCount: 500, propertyExpected: 500 }), false)                  // no floor published: not graded
  // older data with no expected count: the own count alone
  assert.equal(propertyGraded({ propertyCount: 149, propertyMin: 150 }), false)
  assert.equal(propertyGraded({ propertyCount: 150, propertyMin: 150 }), true)
  assert.equal(propertyGraded({}), false)
  const mk = (key, v, extra = {}) => ({ key, change5y: v, change5yWeight: 1, sales12: 10 + v, yield: v, violentRate: 1, violentCount: 80, violentExpected: 90, propertyRate: v / 10, propertyCount: 200, propertyExpected: 220, propertyMin: 150, ...extra })
  const areas = Array.from({ length: 20 }, (_, i) => mk(`a${i}`, i))
  const st = areaStandings(areas)
  assert.ok(st.get('a0').pctl.propertyRate > st.get('a19').pctl.propertyRate)      // fewer incidents grade higher
  const gone = areaStandings(areas.map((a) => ({ ...a, propertyRate: null, propertyCount: null })))
  assert.equal(gone.get('a0').pctl.propertyRate, undefined)
  assert.equal(gradeShown(mk('x', 3, { propertyCount: 40 }), 'propertyRate'), true)                     // large area (220 expected): solid
  assert.equal(gradeShown(mk('x', 3, { propertyCount: 40, propertyExpected: 60 }), 'propertyRate'), false)
  assert.equal(gradeShown(mk('x', 3), 'propertyRate'), true)
  assert.equal(whyNA(mk('x', 3, { propertyCount: 40, propertyExpected: 60 }), 'propertyRate'), 'Small area, only 40 incidents')
  assert.equal(whyNA(mk('x', 3), 'propertyRate'), null)
  assert.equal(whyNA(mk('x', 3, { propertyRate: null, propertyCount: null }), 'propertyRate'), null)   // no figure: no line
}

// 13. ?w= links: seven numbers now; six-number links (before property incidents) and five-number links still work
{
  assert.deepEqual(weightLink('5,0,1,1,2,1,3'), [5, 0, 1, 1, 2, 1, 3])
  assert.deepEqual(weightLink('5,2,1,1,2,1'), [5, 2, 1, 1, 2, 1, 0])
  assert.deepEqual(weightLink('5,1,1,2,1'), [5, 0, 1, 1, 2, 1, 0])
  assert.equal(weightLink('0,0,0,0,0,0,0'), null)
  assert.equal(weightLink('5,0,1,1,2,1,6'), null)
  assert.equal(weightLink('1,2,3'), null)
  assert.equal(weightLink(''), null)
}

// 14. hollow grades: every figure is graded from its shrunk value; few sales or a small area draw it hollow, not N/A
{
  const a = { key: 'x', change5y: 30, change5yWeight: 0.4, change5ySales: 36, medianYoY: 5, change1yWeight: 0.9, change1ySales: 200, sales12: 50,
    violentRate: 9, violentCount: 41, violentExpected: 30, propertyRate: 30, propertyCount: 160, propertyExpected: 170, propertyMin: 150 }
  assert.equal(gradeHollow(a, 'change5y'), true)
  assert.equal(gradeHollow(a, 'change1y'), false)
  assert.equal(gradeHollow(a, 'violentRate'), true)
  assert.equal(gradeHollow(a, 'propertyRate'), false)
  assert.equal(gradeHollow({ ...a, propertyExpected: 149 }, 'propertyRate'), false)            // a high count in a small area: solid
  assert.equal(gradeHollow({ ...a, propertyExpected: 149, propertyCount: 149 }, 'propertyRate'), true)   // small and few: rough
  assert.equal(gradeHollow({ ...a, propertyCount: 149 }, 'propertyRate'), false)              // a low count in a large area: solid
  assert.equal(gradeHollow({ ...a, violentCount: 32, violentExpected: 330 }, 'violentRate'), false)   // Bustleton-like: solid
  assert.equal(gradeHollow(a, 'sales12'), false)
  // a thin top-percentile change is graded from its shrunk percentile: 50 + 0.4 x (95 - 50) = 68 -> B, not A
  assert.equal(gradeOf(shrunkGrowth(95, 0.4)), 'B')
  assert.equal(gradeOf(shrunkGrowth(95, 0.9)), 'A')
  assert.equal(gradeOf(shrunkGrowth(5, 0)), 'C')                  // no weight at all: the middle grade
  assert.equal(hollowTip(a, 'change5y', 'C'), 'Rough grade: only 36 sales')
  assert.equal(hollowTip(a, 'violentRate', 'D'), 'Rough grade: small area, only 41 incidents')
  assert.equal(hollowTip({ ...a, violentCount: 1 }, 'violentRate', 'D'), 'Rough grade: small area, only 1 incident')
  assert.equal(gradeHollow({ ...a, violentCount: 80 }, 'violentRate'), false)                  // small area, many incidents: solid
  assert.equal(hollowTip({ ...a, propertyExpected: 90, propertyCount: 60 }, 'propertyRate', 'C'), 'Rough grade: small area, only 60 incidents')
  // older data without expected counts: the own-count rule, not everything hollow
  const old = { ...a, violentExpected: undefined, propertyExpected: undefined }
  assert.equal(gradeHollow(old, 'violentRate'), true)
  assert.equal(gradeHollow(old, 'propertyRate'), false)
  assert.equal(gradeHollow({ ...old, violentCount: 60 }, 'violentRate'), false)
  assert.equal(hollowTip(a, 'change1y', 'C', true), FLAT_LINE)
  assert.equal(gradeTip('B', 'change5y', 'Philadelphia'), 'Top 40% of Philadelphia areas for 5-yr growth')
  for (const t of [hollowTip(a, 'change5y', 'C'), hollowTip(a, 'violentRate', 'C'), FLAT_LINE]) assert.ok(!/pulled|shrunk|weighted toward|closer to average/i.test(t))
}

// 15. property labels: one header and one definition (per 1,000 residents) in every city
{
  assert.equal(propertyHead(), 'Property / 1k')
  assert.equal(PROPERTY_DEF, 'Police-recorded property incidents per 1,000 residents')
  assert.ok(!/worker|people/i.test(PROPERTY_DEF))
  assert.equal(incidentsWord(1), '1 incident')
  assert.equal(incidentsWord(1200), '1,200 incidents')
  assert.equal(whyThin({ residents: 3000, propertyCount: 0 }, 'property'), '0 incidents in 12 months, too few for a rate')
  assert.equal(whyThin({ residents: 900, propertyCount: null }, 'property'), 'Only 900 residents, too few for a rate')
  assert.equal(whyThin({ crimeChangeFewest: 1 }, 'crime'), 'Only 1 incident, too few to tell')
}

// 16. buyer competition: a plain word, never a grade; no percentile moves with or without it
{
  assert.equal(BUYER_LABEL, 'Buyer competition')
  assert.equal(BUYER_TIP, 'Views per listing here vs the rest of the city')
  assert.equal(buyerLevel({ buyerCompetition: 'high' }), 'High')
  assert.equal(buyerLevel({ buyerCompetition: 'typical' }), 'Typical')
  assert.equal(buyerLevel({ buyerCompetition: 'low' }), 'Low')
  assert.equal(buyerLevel({ buyerCompetition: null }), null)
  assert.equal(buyerLevel({}), null)
  const data = JSON.parse(readFileSync(new URL('../../public/data/philadelphia/areas.json', import.meta.url)))
  const strip = data.areas.map(({ buyerCompetition, buyerAttention, ...a }) => a)
  const flip = data.areas.map((a) => ({ ...a, buyerCompetition: a.buyerCompetition === 'high' ? 'low' : 'high', buyerAttention: -(a.buyerAttention ?? 0) }))
  const pctls = (xs) => JSON.stringify([...areaStandings(xs)])
  assert.equal(pctls(flip), pctls(strip))
}

// the 40%-missing-weight rule at its boundary: exactly 40% missing is kept, more is left out
{
  const two = ['yield', 'crime']
  const row = [{ key: 'a', pctl: { yield: 70 } }]
  assert.deepEqual(rankPool(row, two, { yield: 6, crime: 4 }).ranked.map((r) => r.key), ['a'])
  assert.deepEqual(rankPool(row, two, { yield: 6, crime: 4 }).ranked[0].incomplete, ['crime'])
  assert.deepEqual(rankPool(row, two, { yield: 6, crime: 5 }).ranked, [])
  assert.deepEqual(rankPool(row, two, { yield: 6, crime: 5 }).hidden, [])
}

console.log('all grades checks passed')
