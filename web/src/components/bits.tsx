import { ReactNode, useEffect, useId, useRef } from 'react'
import { pct } from '../lib/format'
import { InfoTip } from './InfoTip'
import { EST_TIP } from '../lib/roll'

/** Phones stack the detail panel away from the map and table that select it: bring it into view after a pick.
 *  'nearest' leaves it alone when it is already on screen. */
/** The yellow "!" marks: remember where the mark sits so its tip can open within the screen on phones (styles.css). */
export function placeTip(e: { currentTarget: HTMLElement }) {
  e.currentTarget.style.setProperty('--tip-x', `${Math.round(e.currentTarget.getBoundingClientRect().left)}px`)
}

export function revealOnPhone(el: Element | null | undefined) {
  if (!el || window.innerWidth >= 900) return
  const smooth = !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  requestAnimationFrame(() => el.scrollIntoView({ block: 'nearest', behavior: smooth ? 'smooth' : 'auto' }))
}

/** One home's price where it is estimated from the tax roll (San Francisco): "≈" and a hover label (lib/roll.ts). */
export function Est({ on, children }: { on: boolean | undefined; children: ReactNode }) {
  return on ? <span className="est" title={EST_TIP}>≈{children}</span> : <>{children}</>
}

/** A change figure. Rising prices are not "good" or "bad", so direction is shown by arrow, not colour. */
export function Delta({ value, suffix, points, short }: {
  value: number | null | undefined; suffix?: string
  points?: boolean   // the value is a change in percentage points, not a percent change
  short?: boolean    // show a dash rather than words when there is no comparison
}) {
  if (value == null) return <span className="delta muted">{short ? '–' : 'no comparison yet'}</span>
  // plain words, not ticker arrows: "up 4.3%", "down 1.2 points", "about flat"
  const word = value > 0.05 ? 'up' : value < -0.05 ? 'down' : 'about flat'
  const text = word === 'about flat' ? '' : points ? ` ${Math.abs(value).toFixed(1)} points` : ` ${pct(Math.abs(value)).replace('+', '')}`
  return <span className="delta">{word}{text}{suffix ? ` ${suffix}` : ''}</span>
}

export function StatTile({ label, value, children, hero }: { label: ReactNode; value: string; children?: ReactNode; hero?: boolean }) {
  return (
    <div className={`tile ${hero ? 'hero' : ''}`}>
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      <div className="tile-foot">{children}</div>
    </div>
  )
}

export function Segmented<T extends string>({ options, value, onChange, label }: {
  options: { id: T; label: string }[]; value: T; onChange: (v: T) => void; label: string
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.id} className={o.id === value ? 'on' : ''} aria-pressed={o.id === value} onClick={() => onChange(o.id)}>{o.label}</button>
      ))}
    </div>
  )
}

export const TYPE_COLOR: Record<string, string> = {
  'All homes': 'var(--series-1)',
  'Single family': 'var(--type-1)',
  Condo: 'var(--type-2)',
  'Co-op': 'var(--type-3)',
  'Multi-family': 'var(--type-4)',
}

export function SortHead<K extends string>({ id, label, sort, onSort, num, className }: {
  id: K; label: string; sort: { key: K; dir: 1 | -1 }; onSort: (k: K) => void; num?: boolean; className?: string
}) {
  const on = sort.key === id
  return (
    <th className={[num ? 'num' : '', className ?? ''].filter(Boolean).join(' ')} aria-sort={on ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'}>
      <button className="sort" onClick={() => onSort(id)}>
        {label}<span className="sort-mark">{on ? (sort.dir === 1 ? '↑' : '↓') : ''}</span>
      </button>
    </th>
  )
}

/** "N/A" where a figure is too thin to work out (too few sales, residents or incidents), in the muted N/A style, with
 *  the reason in an instant popover (InfoTip; `hover` inside a button whose tap does something else). */
export function NAVal({ title, hover }: { title?: string | null; hover?: boolean }) {
  return <InfoTip tip={title ?? 'Too few to tell'} mode={hover ? 'hover' : 'full'}><span className="na-val">N/A</span></InfoTip>
}

/** A sortable column header whose label carries a definition in an instant popover (shown on hover, and on focus, so
 *  a tap that sorts also shows it). */
export function SortHeadTip<K extends string>({ tip, ...p }: Parameters<typeof SortHead<K>>[0] & { tip: string }) {
  const on = p.sort.key === p.id
  return (
    <th className={[p.num ? 'num' : '', p.className ?? ''].filter(Boolean).join(' ')} aria-sort={on ? (p.sort.dir === 1 ? 'ascending' : 'descending') : 'none'}>
      <InfoTip tip={tip} mode="hover"><button className="sort" onClick={() => p.onSort(p.id)} aria-description={tip}>
        {p.label}<span className="sort-mark">{on ? (p.sort.dir === 1 ? '↑' : '↓') : ''}</span>
      </button></InfoTip>
    </th>
  )
}

/** The neighborhood card's watchlist button (also on the Neighborhoods page). */
export function WatchButton({ on, onClick }: { on: boolean; onClick: () => void }) {
  return <button className={`ghost small f-watch-btn ${on ? 'on' : ''}`} aria-pressed={on} onClick={onClick}>{on ? '★ Watching' : '☆ Watch'}</button>
}

/** A table in a modal sheet over a dimmed page (Find areas' all-areas table): a native <dialog>, so the page behind is
 *  inert, focus stays inside and goes back to the link that opened it, and Escape closes it, as do Close and a click on
 *  the dimmed page. `tools` sit beside the title (a filter, a search box); the body scrolls inside the sheet. */
export function TableDialog({ open, onClose, title, tools, children }: {
  open: boolean; onClose: () => void; title: ReactNode; tools?: ReactNode; children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    else if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog ref={ref} className="t-dialog" aria-labelledby={`${id}-t`} onClose={onClose}
      onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      {open && <div className="t-dialog-sheet">
        <header className="t-dialog-head">
          <h3 id={`${id}-t`}>{title}</h3>
          {tools}
          <button type="button" className="lc-link t-dialog-close" onClick={onClose}>Close</button>
        </header>
        {children}
      </div>}
    </dialog>
  )
}
