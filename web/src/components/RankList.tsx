// Find areas: every ranked area in a short scrolling box, and the "Your areas" row (pages/Screener.tsx).
import '../styles/finder-list.css'
import { KeyboardEvent, ReactNode, useEffect, useRef, useState } from 'react'
import { Area } from '../lib/data'
import { usdCompact } from '../lib/format'
import { Fifth } from '../lib/grades'
import { revealInBox } from '../lib/scrollWithin'

export interface Row { area: Area; fifth: Fifth; rank: number }
/** the fade at the box's foot: a row brought into view clears it */
const FADE = 40

/** Every ranked area, best match first, in a box about six rows tall that scrolls on its own. A new selection (from
 *  the map, the keyboard or a row) is brought into view inside the box only; the page never moves. Arrow keys,
 *  Home and End move the selection. */
export function RankList({ rows, selKey, select, open, mark, figure, onFifths, medianWindow }: {
  rows: Row[]; selKey: string | undefined
  medianWindow: string             // the median's window in words: "12 months to Jul 2026"
  select: (key: string) => void   // choose without moving the page (map, keyboard)
  open: (key: string) => void     // a tap or click on a row
  mark: (a: Area) => ReactNode; figure: (a: Area) => string | null; onFifths: () => void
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
    rowEl(r.area.key)?.querySelector<HTMLElement>('.tv-pick')?.focus({ preventScroll: true })
  }
  return <section className="card tv-top">
    <header className="tv-head"><h3>Best matches for your goal</h3><span className="muted tv-count">{rows.length} areas</span>
      <button className="ghost small" onClick={onFifths}>View by fifth</button>
      <p className="tv-hint">Median sale prices over the {medianWindow}. Star an area to follow its homes for sale.</p></header>
    <div className={`tv-scroll ${atEnd ? 'end' : ''}`}>
      <ol className="tv-toplist" ref={box} tabIndex={0} aria-label={`${rows.length} areas, best match first`} onKeyDown={onKey}
        onScroll={(e) => { const el = e.currentTarget; setAtEnd(el.scrollTop + el.clientHeight >= el.scrollHeight - 4) }}>
        {rows.map((r) => <li key={r.area.key} data-key={r.area.key} className={`${r.area.key === selKey ? 'on' : ''} tv-row`}>
          <button className="tv-pick" aria-current={r.area.key === selKey ? 'true' : undefined} onClick={() => open(r.area.key)}>
            <span className="tv-n">{r.rank}</span>
            <span className="tv-name">{r.area.name}</span>
            {/* the area's median sale price over the 12 months the ranking uses (areas.json median12) */}
            <span className="tv-fig" title={r.area.median12 != null ? `Median sale price, ${medianWindow}` : undefined}>{figure(r.area)}
              {figure(r.area) && r.area.median12 != null && ' · '}
              {r.area.median12 != null && <><span className="mp-l">{usdCompact(r.area.median12)} median sale price</span><span className="mp-s">median {usdCompact(r.area.median12)}</span></>}</span>
          </button>
          {mark(r.area)}
        </li>)}
      </ol>
    </div>
  </section>
}

/** Saved areas: one line of small removable chips and a link to their listings; nothing when none are saved. */
export function YourAreas({ list, nameOf, remove, href }: { list: string[]; nameOf: (k: string) => string; remove: (k: string) => void; href: string }) {
  if (!list.length) return null
  return <div className="tv-yours" role="region" aria-label="Your areas">
    <span className="tv-yours-k">Your areas</span>
    <span className="tv-yours-list">{list.map((k) => <button key={k} className="tv-ychip" aria-label={`Remove ${nameOf(k)} from your areas`} onClick={() => remove(k)}>{nameOf(k)}<span aria-hidden="true">×</span></button>)}</span>
    <a className="tv-go" href={href}>Their listings →</a>
  </div>
}
