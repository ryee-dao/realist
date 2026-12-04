import { CSSProperties, KeyboardEvent, useEffect, useRef, useState } from 'react'
import { City } from '../lib/data'
import { pct, usd, usdCompact } from '../lib/format'
import { periods } from '../lib/period'
import Sparkline from '../charts/Sparkline'

/** The cities with their own tile, in order. Every other city in index.json goes in the last tile's menu, so a new
 *  city needs no change here. */
export const PINNED = ['philadelphia', 'nyc', 'chicago']

/** One city's price figures: the 12-month median and its change on the 12 months before (the figures Areas and
 *  Market use). Where the data is old, the year of the prices sits beside the change (lib/period.ts). */
function Figures({ c, spark = true }: { c: City; spark?: boolean }) {
  const p = periods(c)
  const chg = c.kpi.median12YoY
  return <>
    <small>{c.shortName ?? c.name}</small>
    <b>{c.priceSource && '≈'}<span className="t-full">{usd(c.kpi.median12)}</span><span className="t-short">{usdCompact(c.kpi.median12)}</span>
      <em>{chg != null && <span className="t-chg">{`${chg > 0 ? '▲' : '▼'} ${pct(Math.abs(chg)).replace('+', '')}`}</span>}{p.when && <span className="t-when">{p.when}</span>}</em></b>
    {spark && <Sparkline values={c.spark} width={88} height={30} />}
  </>
}

const tileTitle = (c: City) => {
  const p = periods(c)
  return `${c.name}: median sale price, ${p.last12}, and its change ${p.vsPrev12}${c.priceSource ? ' (prices inferred from the tax roll)' : ''}`
}

export default function CityBar({ cities, city, page }: { cities: City[]; city: City; page: string }) {
  const pinned = PINNED.flatMap((id) => cities.filter((c) => c.id === id))
  const rest = cities.filter((c) => !PINNED.includes(c.id))
  // a lone extra city needs no menu: it gets a tile like the others
  const tiles = rest.length > 1 ? pinned : [...pinned, ...rest]
  const menu = rest.length > 1 ? rest : []
  const slots = tiles.length + (menu.length ? 1 : 0)
  return (
    <nav className={`ticker ${slots > 3 ? 'many' : ''}`} aria-label="City" style={{ '--cities': slots } as CSSProperties}>
      {tiles.map((c) => (
        <a key={c.id} href={`#/${c.id}/${page}`} className={`${c.id === city.id ? 'on' : ''} ${periods(c).dated ? 'dated' : ''}`}
          aria-current={c.id === city.id ? 'true' : undefined} title={tileTitle(c)}>
          <Figures c={c} />
        </a>
      ))}
      {menu.length > 0 && <MoreCities cities={menu} city={city} page={page} />}
    </nav>
  )
}

/** The last tile: a menu of the other cities. Shows the current city's figures when it is one of them, else "More
 *  cities". A button with a menu (aria-haspopup); arrows move, Enter opens, Escape and an outside click close. */
function MoreCities({ cities, city, page }: { cities: City[]; city: City; page: string }) {
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const items = useRef<(HTMLAnchorElement | null)[]>([])
  const current = cities.find((c) => c.id === city.id) ?? null

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])
  useEffect(() => setOpen(false), [city.id, page])

  const focusItem = (i: number) => items.current[(i + cities.length) % cities.length]?.focus()
  const openAt = (i: number) => { setOpen(true); requestAnimationFrame(() => focusItem(i)) }
  const onButtonKey = (e: KeyboardEvent) => {
    if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openAt(0) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); openAt(cities.length - 1) }
    else if (e.key === 'Escape') setOpen(false)
  }
  const onMenuKey = (e: KeyboardEvent) => {
    const at = items.current.findIndex((el) => el === document.activeElement)
    if (e.key === 'ArrowDown') { e.preventDefault(); focusItem(at + 1) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); focusItem(at - 1) }
    else if (e.key === 'Home') { e.preventDefault(); focusItem(0) }
    else if (e.key === 'End') { e.preventDefault(); focusItem(cities.length - 1) }
    else if (e.key === 'Escape') { e.preventDefault(); setOpen(false); button.current?.focus() }
    else if (e.key === 'Tab') setOpen(false)
  }

  return (
    <div className={`t-more ${current ? 'on' : ''} ${current && periods(current).dated ? 'dated' : ''} ${open ? 'open' : ''}`} ref={wrap}>
      <button ref={button} type="button" className="t-more-btn" aria-haspopup="menu" aria-expanded={open} aria-controls="city-menu"
        aria-label={current ? `${current.name}, switch to another city` : 'More cities'} title={current ? tileTitle(current) : undefined}
        onClick={() => setOpen(!open)} onKeyDown={onButtonKey}>
        {current ? <Figures c={current} /> : <><small><span className="t-full">More cities</span><span className="t-short">More</span></small><b className="t-more-n">+{cities.length}</b></>}
        <svg className="t-caret" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && (
        <div className="t-menu" id="city-menu" role="menu" aria-label="More cities" onKeyDown={onMenuKey}>
          {cities.map((c, i) => {
            const p = periods(c)
            return (
              <a key={c.id} ref={(el) => { items.current[i] = el }} role="menuitem" href={`#/${c.id}/${page}`}
                className={c.id === city.id ? 'on' : ''} aria-current={c.id === city.id ? 'true' : undefined}
                onClick={() => setOpen(false)}>
                <span className="t-menu-name">{c.name}</span>
                <span className="t-menu-price">{c.priceSource && '≈'}{usdCompact(c.kpi.median12)}{p.when && <small> {p.when}</small>}</span>
              </a>
            )
          })}
        </div>
      )}
    </div>
  )
}
