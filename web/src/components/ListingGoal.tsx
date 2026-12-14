// New listings' area fifths, ranked for the visitor's goal and weights exactly as Find areas ranks them (lib/goal.ts),
// with the same goal buttons and sliders (GoalWeights.tsx). The choice is shared with Find areas (lib/useGoal.ts).
import '../styles/listing-goal.css'
import { useCallback, useDeferredValue, useMemo, useState } from 'react'
import { Area, City } from '../lib/data'
import { effectiveWeights, factorsFor, FactorDef, goalFifthTip, goalLabel, goalPool, goalRank, goalScope, MIN_SALES, Scope } from '../lib/goal'
import { Fifth } from '../lib/grades'
import { periods } from '../lib/period'
import { GoalState, useGoal } from '../lib/useGoal'
import { GoalPicker, WeightSliders } from './GoalWeights'
import { InfoTip } from './InfoTip'

export interface ListingFifths {
  goal: GoalState; scope: Scope; factors: FactorDef[]; fifths: Map<string, Fifth>; label: string
  /** how many areas are ranked (the N of "top fifth of N") */
  n: number
  /** a fifth's hover text: "Upper fifth of 102 Philadelphia areas for Homebuyer: …" */
  fifthTip: (f: Fifth) => string
  /** why an area has no rank (shown in its N/A mark), or null where no N/A should show: ranks off or nothing ranked */
  naTip: (key: string) => string | null
}

/** Every area's fifth for the chosen goal (none where `on` is false: lib/period.ts rankShown). */
export function useListingFifths(city: City, areas: Area[] | undefined, through: string | undefined, on: boolean): ListingFifths {
  const list = areas ?? []
  const scope = useMemo(() => goalScope(city, list), [city, areas])   // eslint-disable-line react-hooks/exhaustive-deps
  const goal = useGoal(scope.presets)
  const dw = useDeferredValue(goal.w)
  const pool = useMemo(() => (on ? goalPool(list) : []), [areas, on])   // eslint-disable-line react-hooks/exhaustive-deps
  const fifths = useMemo(() => new Map(goalRank(pool, effectiveWeights(dw, scope.offered)).ranked.map((r) => [r.key, r.fifth])), [pool, dw, scope])
  const n = fifths.size
  const P = periods(city, through ?? city.through)
  const factors = factorsFor(P).filter((f) => scope.offered(f.id))
  const label = goalLabel(goal.preset, scope.presets)
  const inPool = useMemo(() => new Set(pool.map((r) => r.key)), [pool])
  // the same two reasons goalPool and rankPool leave an area out: too few sales, or too little data for the goal's measures.
  // Both tips stay the same function while what they read is unchanged, and change when it does (New listings' rows
  // draw again only on a changed prop)
  const naTip = useCallback((key: string) => (!n || fifths.has(key) ? null
    : inPool.has(key) ? 'Not ranked: too little data here for this goal.'
    : `Not ranked: fewer than ${MIN_SALES} sales here a year, too few to rank.`), [n, fifths, inPool])
  const fifthTip = useCallback((f: Fifth) => goalFifthTip(f, n, label, city.name), [n, label, city.name])
  return { goal, scope, factors, fifths, n, label, naTip, fifthTip }
}


/** The goal buttons, open by default with their sliders; on a phone the sliders fold behind "Weights" so the cards
 *  stay near the top. */
export function ListingGoal({ t, cityName }: { t: ListingFifths; cityName: string }) {
  // one line until asked: the goal in words and "Change"; the goal buttons, sliders and note open beneath it
  const [open, setOpen] = useState(false)
  return <div className={`lc-goal ${open ? 'open' : ''}`} aria-label="Area rank goal">
    <div className="lc-goal-line">
      <span>Areas ranked for <b>{t.label.toLowerCase()}</b></span>
      <InfoTip tip={`Areas in ${cityName} ranked on a few measures for your goal, split into five equal groups. The rank is not a rating of the area. Same choice as Find areas.`} label="About area ranks"><span className="q-mark" aria-hidden="true">?</span></InfoTip>
      <button className="lc-link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Done' : 'Change'}</button>
    </div>
    {open && <div className="lc-goal-row"><GoalPicker goal={t.goal} presets={t.scope.presets} /></div>}
    {open && <WeightSliders factors={t.factors} goal={t.goal} className="lc-goal-w" />}
  </div>
}
