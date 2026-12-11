// New listings' area tiers, ranked for the visitor's goal and weights exactly as Find areas ranks them (lib/goal.ts),
// with the same goal buttons and sliders (GoalWeights.tsx). The choice is shared with Find areas (lib/useGoal.ts).
import '../styles/listing-goal.css'
import { useDeferredValue, useMemo, useState } from 'react'
import { Area, City } from '../lib/data'
import { effectiveWeights, factorsFor, FactorDef, goalLabel, goalPool, goalRank, goalScope, goalTierTip, MIN_SALES, Scope } from '../lib/goal'
import { Tier } from '../lib/grades'
import { periods } from '../lib/period'
import { GoalState, useGoal } from '../lib/useGoal'
import { GoalPicker, WeightSliders } from './GoalWeights'
import { InfoTip } from './InfoTip'

export interface ListingTiers {
  goal: GoalState; scope: Scope; factors: FactorDef[]; tiers: Map<string, Tier>; tierTip: (t: Tier) => string; label: string
  /** why an area has no tier (shown in its N/A square), or null where no N/A should show: tiers off or nothing ranked */
  naTip: (key: string) => string | null
}

/** Every area's tier for the chosen goal (none where `on` is false: lib/period.ts tiersShown). */
export function useListingTiers(city: City, areas: Area[] | undefined, through: string | undefined, on: boolean): ListingTiers {
  const list = areas ?? []
  const scope = useMemo(() => goalScope(city, list), [city, areas])   // eslint-disable-line react-hooks/exhaustive-deps
  const goal = useGoal(scope.presets)
  const dw = useDeferredValue(goal.w)
  const pool = useMemo(() => (on ? goalPool(list) : []), [areas, on])   // eslint-disable-line react-hooks/exhaustive-deps
  const tiers = useMemo(() => {
    const out = new Map<string, Tier>()
    goalRank(pool, effectiveWeights(dw, scope.offered)).ranked.forEach((r) => out.set(r.key, r.tier))
    return out
  }, [pool, dw, scope])
  const P = periods(city, through ?? city.through)
  const factors = factorsFor(P).filter((f) => scope.offered(f.id))
  const label = goalLabel(goal.preset, scope.presets)
  const inPool = useMemo(() => new Set(pool.map((r) => r.key)), [pool])
  // the same two reasons goalPool and rankPool leave an area out: too few sales, or too little data for the goal's measures
  const naTip = (key: string) => (!tiers.size || tiers.has(key) ? null
    : inPool.has(key) ? 'Not ranked: too little data here for this goal.'
    : `Not ranked: fewer than ${MIN_SALES} sales here a year, too few to rank.`)
  return { goal, scope, factors, tiers, label, naTip, tierTip: (t) => goalTierTip(t, label, city.name) }
}


/** The goal buttons, open by default with their sliders; on a phone the sliders fold behind "Weights" so the cards
 *  stay near the top. */
export function ListingGoal({ t, cityName }: { t: ListingTiers; cityName: string }) {
  // one line until asked: the goal in words and "Change"; the goal buttons, sliders and note open beneath it
  const [open, setOpen] = useState(false)
  return <div className={`lc-goal ${open ? 'open' : ''}`} aria-label="Area rank goal">
    <div className="lc-goal-line">
      <span>Areas ranked for <b>{t.label.toLowerCase()}</b></span>
      <InfoTip tip={`Areas in ${cityName} ranked on a few measures for your goal: S top 10%, A 20%, B 30%, C 25%, D 15%. The rank is not a rating of the area. Same choice as Find areas.`} label="About area ranks"><span className="q-mark" aria-hidden="true">?</span></InfoTip>
      <span className="muted" aria-hidden="true">·</span>
      <button className="lc-link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Done' : 'Change'}</button>
    </div>
    {open && <div className="lc-goal-row"><GoalPicker goal={t.goal} presets={t.scope.presets} /></div>}
    {open && <WeightSliders factors={t.factors} goal={t.goal} className="lc-goal-w" />}
  </div>
}
