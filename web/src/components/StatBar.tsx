// One figure of the Neighborhoods profile, as a stat bar: where the area sits among the city's areas, lowest to highest.
import type { CSSProperties, ReactNode } from 'react'
import { barColour, barLabel, barStep, Caveat, Direction } from '../lib/statBar'
import '../styles/scales.css'   // the --inc and --price colours

/**
 * One row, on one line where there is room: the label, the city's lowest figure, a bar filled from the left to the
 * area's position (coloured by its fifth, green to red where a direction is better, one neutral blue where none is) with
 * a tick at the city's middle, the city's highest figure, then the figure with a quieter note beside it.
 * `rough`: low confidence in the figure's data (lib/statBar.ts caveatOf): the bar is hatched, the words `caveat`
 * ("small sample", "low confidence") follow the figure, muted, and are said in the bar's text alternative with
 * `roughWhy` (show it on hover through `tip`). `pool`: what the areas are called in that text ("Norfolk's districts").
 * `pctl` null: no bar (the value carries the N/A and its reason). `ends`: the lowest and highest figures in the city.
 * Spans only, so a row can sit inside a button.
 */
export function StatBar({ label, value, pctl, better, rough, caveat = 'small sample', note, tip, ends, pool, roughWhy }: {
  label: ReactNode; value: ReactNode; pctl: number | null; better: Direction
  rough?: boolean; caveat?: Caveat; note?: ReactNode; tip?: string; ends?: [string, string]; pool?: string; roughWhy?: string
}) {
  const step = barStep(pctl)
  const alt = barLabel({ pctl, better, pool, caveat: rough ? caveat : undefined, roughWhy: rough ? roughWhy : undefined })
  return (
    <span className="sb-row">
      <span className="sb-label">{label}</span>
      <span className="sb-track-wrap">
        {step != null && <>
          {ends && <span className="sb-end lo" aria-hidden="true">{ends[0]}</span>}
          <span className={`sb-track ${rough ? 'rough' : ''}`} role="img" aria-label={alt ?? undefined} title=""
            style={{ '--sb-fill': barColour(step, better) } as CSSProperties}>
            <i className="sb-fill" style={{ width: `${Math.max(pctl!, 1)}%` }} />
            <b className="sb-mid" aria-hidden="true" />
            {tip && <span className="sb-tip" aria-hidden="true">{tip}</span>}
          </span>
          {ends && <span className="sb-end hi" aria-hidden="true">{ends[1]}</span>}
        </>}
      </span>
      <span className="sb-fig">
        <span className="sb-val">{value}</span>
        {note && <span className="sb-note">{note}</span>}
        {rough && <span className="sb-caveat">({caveat})</span>}
      </span>
    </span>
  )
}
