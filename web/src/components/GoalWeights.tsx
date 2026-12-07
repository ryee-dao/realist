// The goal buttons and weight sliders, shared by Find areas and New listings (lib/goal.ts, lib/useGoal.ts).
import { Segmented } from './bits'
import { Factor, FactorDef, Preset } from '../lib/goal'
import { GoalState } from '../lib/useGoal'
import { WEAK_BELOW } from '../lib/grades'

/** The goal presets as one segmented control; "Custom" appears while the weights match no goal. */
export function GoalPicker({ goal, presets }: { goal: GoalState; presets: Preset[] }) {
  return <Segmented label="Goal" value={goal.preset} onChange={goal.choose}
    options={[...presets.map((p) => ({ id: p.id, label: p.label })), ...(goal.preset === 'custom' ? [{ id: 'custom', label: 'Custom' }] : [])]} />
}

/** One 0–5 slider per factor offered; `must` adds Find areas' must-have toggles. */
export function WeightSliders({ factors, goal, must, className = '' }: {
  factors: FactorDef[]; goal: GoalState; must?: { on: Factor[]; toggle: (f: Factor) => void }; className?: string
}) {
  const w = goal.w
  return (
    <div className={`weights f-weights n${factors.length} ${className}`.trim()}>
      {factors.map((f) => (
        <div className="weight" key={f.id}>
          <label className="weight-top" htmlFor={`w-${f.id}`} title={f.hint}><b><span className="f-lg">{f.label}</span><span className="f-sm">{f.short}</span></b><span>{w[f.id] === 0 ? 'ignored' : `weight ${w[f.id]}`}</span></label>
          <div className="f-slide">
            <input id={`w-${f.id}`} type="range" min={0} max={5} step={1} value={w[f.id]} onChange={(e) => goal.setWeight(f.id, +e.target.value)} />
            {must && <button className={`f-must ${must.on.includes(f.id) ? 'on' : ''}`} aria-pressed={must.on.includes(f.id)} onClick={() => must.toggle(f.id)}
              title={`Must: hide areas graded D or E on ${f.label.toLowerCase()} (bottom ${WEAK_BELOW}%)`}>must</button>}
          </div>
        </div>
      ))}
    </div>
  )
}
