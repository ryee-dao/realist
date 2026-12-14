// Find areas: every ranked area in the side sheet, and the "Your areas" row (pages/Screener.tsx).
import '../styles/finder-list.css'
import { KeyboardEvent, ReactNode, useEffect, useRef, useState } from 'react'
import { Area } from '../lib/data'
import { usdCompact } from '../lib/format'
import { Fifth } from '../lib/grades'
import { revealInBox } from '../lib/scrollWithin'

export interface Row { area: Area; fifth: Fifth; rank: number }
/** the fade at the box's foot: a row brought into view clears it */
const FADE = 40

/** Every ranked area, best match first, in a box that scrolls on its own (or, beside the map on wide screens, running
 *  down the page): rank, name, the goal's main figure and the median sale price. A new selection (from the map, the
 *  keyboard or a row) is brought into view inside the box only; the page moves only for the keyboard where the list
 *  runs down the page. Arrow keys, Home and End move the selection. `figureLabel` names the figure once, under the
 *  list ("Rental yield"); `onFifths` is left out where the pool is too small for fifths. */
export function RankList({ rows, selKey, select, open, mark, figure, figureLabel, onFifths, medianWindow }: {
  rows: Row[]; selKey: string | undefined
  medianWindow: string             // the median's window in words: "12 months to Jul 2026" (said in the goal's help; here on hover)
  select: (key: string) => void   // choose without moving the page (map, keyboard)
  open: (key: string) => void     // a tap or click on a row
  mark: (a: Area) => ReactNode; figure: (a: Area) => string | null; figureLabel: string | null; onFifths?: () => void
}) {
  const box = useRef<HTMLOListElement>(null)
  const [atEnd, setAtEnd] = useState(false)
  const rowEl = (key: string | undefined) => (key ? box.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(key)}"]`) ?? null : null)
  useEffect(() => { revealInBox(box.current, rowEl(selKey), { top: 4, bottom: FADE }) }, [selKey])   // eslint-disable-line react-hooks/exhaustive-deps
  const onKey = (e: KeyboardEvent) => {
    const at = rows.findIndex((r) => r.area.key === selKey)
    const to = e.key === 'ArrowDown' ? at + 1 : e.key === 'ArrowUp' ? at - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? rows.length - 1 : null
    if (to == null) return
    e.preventDefault()
    const r = rows[Math.max(0, Math.min(rows.length - 1, to))]
    if (!r) return
    select(r.area.key)
    // in its own scrolling box the box brings the row into view (the effect above); where the list is laid out in the
    // page with no box of its own (Find areas stacked, styles/finder.css) the page does
    const own = !!box.current && box.current.scrollHeight > box.current.clientHeight
    rowEl(r.area.key)?.querySelector<HTMLElement>('.tv-pick')?.focus({ preventScroll: own })
  }
  const words = figureLabel?.toLowerCase()
  return <div className="tv-top">
    <header className="tv-head"><h3>Best matches for your goal</h3>
      {onFifths && <button className="tv-switch" onClick={onFifths}>View by fifth</button>}</header>
    <div className={`tv-scroll ${atEnd ? 'end' : ''}`}>
      <ol className="tv-toplist" ref={box} tabIndex={0} aria-label={`${rows.length} areas, best match first`} onKeyDown={onKey}
        onScroll={(e) => { const el = e.currentTarget; setAtEnd(el.scrollTop + el.clientHeight >= el.scrollHeight - 4) }}>
        {rows.map((r) => {
          const fig = figure(r.area)
          return <li key={r.area.key} data-key={r.area.key} className={`${r.area.key === selKey ? 'on' : ''} tv-row`}>
            <button className="tv-pick" aria-current={r.area.key === selKey ? 'true' : undefined} onClick={() => open(r.area.key)}>
              <span className="tv-n">{r.rank}</span>
              <span className="tv-name">{r.area.name}</span>
              <span className="tv-fig">
                {fig && <b>{fig}<span className="sr-only"> {words}</span></b>}
                {/* the area's median sale price over the 12 months the ranking uses (areas.json median12) */}
                {r.area.median12 != null && <span className="tv-price" title={`Median sale price, ${medianWindow}`}>{usdCompact(r.area.median12)}<span className="sr-only"> median sale price</span></span>}
              </span>
            </button>
            {mark(r.area)}
          </li>
        })}
      </ol>
    </div>
    <p className="tv-key" aria-hidden="true">{figureLabel ? `${figureLabel}, median price` : 'Median price'}</p>
  </div>
}

/** Saved areas: one line of small removable chips and a link to their listings; nothing when none are saved. */
export function YourAreas({ list, nameOf, remove, href }: { list: string[]; nameOf: (k: string) => string; remove: (k: string) => void; href: string }) {
  if (!list.length) return null
  return <div className="tv-yours" role="region" aria-label="Your areas">
    <span className="tv-yours-k">Your areas</span>
    <span className="tv-yours-list">{list.map((k) => <button key={k} className="tv-ychip" aria-label={`Remove ${nameOf(k)} from your areas`} onClick={() => remove(k)}>{nameOf(k)}<span aria-hidden="true">×</span></button>)}</span>
    <a className="tv-go" href={href}>Their listings</a>
  </div>
}
