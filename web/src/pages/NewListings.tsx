import '../styles/finder.css'
import '../styles/listing-cards.css'
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Areas, City, useData } from '../lib/data'
import { Theme } from '../lib/hooks'
import { Tier, TIERS, tierStyle, useRamp } from '../lib/grades'
import { ListingGoal, useListingTiers } from '../components/ListingGoal'
import { tiersShown } from '../lib/period'
import type { ListingPin } from '../components/ListingsMap'
import ListingPanel from '../components/ListingPanel'
import { Breakdown, Card, CardsDoc, CONDO_BASIS, CropImage, EstChip, estimateLabel, FactsLine, modelEstimate, money, NONE_SEEN, OddMark, PHOTO_METHOD, RangeBar, seenCount, shortDate } from '../components/listingParts'
import { clearCount, clearCrops, hasClearInconsistency, ODD_CARD } from '../lib/findings'
import { InfoTip } from '../components/InfoTip'
import { photoReason, Reason, summaryReason } from '../lib/reasons'
import { LastSoldBadge } from '../components/LastSold'
import { safeUrl } from '../lib/safeUrl'
import { areasFromParam, areasParam, rawHashParam, useWatchlist } from '../lib/areaPick'

// ---- area tiers: Find areas' own for the visitor's goal and weights (components/ListingGoal.tsx, lib/goal.ts) ----
const PER_PAGE = 10
const STALE_DAYS = 14   // a home no publisher's read has listed for this long may have sold
// ---- browser storage (never required: a private window just forgets) ----
const HIDE_KEY = (city: string) => `realist-hidden-listings:${city}`
function readJSON<T>(key: string, fallback: T): T {
  try { const v = localStorage.getItem(key); return v ? JSON.parse(v) as T : fallback } catch { return fallback }
}
function writeJSON(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* storage unavailable */ }
}
// ---- filters and sort, kept in the hash query (#/city/listings?min=…&sort=…) ----
// `areas` is kept as written in the link (lib/areaPick.ts areasParam: encoded keys joined by commas); `watch` is the watchlist toggle
type Filters = { min: string; max: string; beds: string; baths: string; tier: string; cond: string; est: string; sort: string; page: string; home: string; areas: string; watch: string }
const DEFAULTS: Filters = { min: '', max: '', beds: '', baths: '', tier: '', cond: '', est: '', sort: 'new', page: '1', home: '', areas: '', watch: '' }
const SORTS = [['new', 'Newest'], ['old', 'Oldest'], ['plo', 'Price: low to high'], ['phi', 'Price: high to low']]
/** The harvested feed is what the listing readers found, not the whole market. */
/** Only where the price model is tested (Philadelphia): homes asking below the usual range first. */
const BELOW_SORT = ['below', 'Below range first']
function readFilters(): Filters {
  const q = new URLSearchParams(window.location.hash.split('?')[1] ?? '')
  const f = Object.fromEntries(Object.entries(DEFAULTS).map(([k, v]) => [k, q.get(k) ?? v])) as Filters
  if (f.sort === 'gap') f.sort = 'below'                    // the old "Most under estimate" link
  if (!['', 'under', 'over', 'in'].includes(f.est)) f.est = ''
  f.areas = areasParam(areasFromParam(rawHashParam('areas') ?? ''))
  return f
}
function hashFor(f: Filters) {
  const q = new URLSearchParams(Object.entries(f).filter(([k, v]) => k !== 'areas' && v !== DEFAULTS[k as keyof Filters]))
  const qs = [q.toString(), f.areas ? `areas=${f.areas}` : ''].filter(Boolean).join('&')
  return `${window.location.hash.split('?')[0]}${qs ? `?${qs}` : ''}`
}
function writeFilters(f: Filters) {
  // a link away (the card's neighbourhood link) fires popstate here first: never rewrite another page's hash
  if (!/\/listings$/.test(window.location.hash.split('?')[0])) return
  try {
    if (hashFor(f) !== window.location.hash) history.replaceState(null, '', hashFor(f))
  } catch { /* not allowed: state just is not shared */ }
}

/** The page is not handed the theme, so follow the attribute the app sets on <html>. */
function useDocTheme(): Theme {
  const get = (): Theme => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark')
  const [theme, setTheme] = useState<Theme>(get)
  useEffect(() => {
    const mo = new MutationObserver(() => setTheme(get()))
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => mo.disconnect()
  }, [])
  return theme
}

// The map (and Leaflet) loads as its own chunk. On a phone the page opens on the list with the map hidden, so the
// map is only made once Map is first chosen; where it shows beside the list, its chunk starts loading straight away.
const PHONE = '(max-width: 760px)'   // the breakpoint where styles/listing-cards.css stacks the map and list
const loadMap = () => import('../components/ListingsMap')
const ListingsMap = lazy(loadMap)
if (!window.matchMedia(PHONE).matches) loadMap().catch(() => {})

const ago = (days: number) => days <= 0 ? 'today' : days === 1 ? 'yesterday' : days < 60 ? `${days} days ago` : `${Math.round(days / 30)} months ago`
const pinLabel = (n: number) => (n >= 995_000 ? `$${(n / 1e6).toFixed(n >= 9_950_000 ? 0 : 1).replace(/[.]0$/, '')}M` : `$${Math.max(1, Math.round(n / 1e3))}K`)
const ageClass = (days: number): 0 | 1 | 2 => (days < 30 ? 0 : days < 90 ? 1 : 2)
const hasSignal = (c: Card, ...names: string[]) => names.some((n) => c.signals?.includes(n))

export default function NewListings({ city }: { city: City }) {
  const { data, error } = useData<CardsDoc>(`${city.id}/listing-cards.json`)
  const { data: areasDoc } = useData<Areas>(`${city.id}/areas.json`)
  const theme = useDocTheme()
  const ramp = useRamp(theme)
  const [hidden, setHidden] = useState<string[]>(() => readJSON<string[]>(HIDE_KEY(city.id), []))
  const [showHidden, setShowHidden] = useState(false)
  const [hover, setHover] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)
  const [view, setView] = useState<'list' | 'map'>('list')
  // made once it would be seen (beside the list, or Map chosen on a phone), then kept so its place and zoom stay
  const [mapSeen, setMapSeen] = useState(() => !window.matchMedia(PHONE).matches)
  const mapOn = mapSeen || view === 'map'
  useEffect(() => { if (view === 'map') setMapSeen(true) }, [view])
  useEffect(() => {
    if (mapSeen) return
    const mq = window.matchMedia(PHONE)
    const on = () => { if (!mq.matches) setMapSeen(true) }   // e.g. a phone turned to landscape: the map now shows
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [mapSeen])
  const [f, setF] = useState<Filters>(readFilters)
  const [drawer, setDrawer] = useState(false)
  const listRef = useRef<HTMLDivElement>(null)
  const [watchlist] = useWatchlist(city.id)
  const areaKeys = useMemo(() => areasFromParam(f.areas), [f.areas])
  const setAreas = (keys: string[]) => set({ areas: areasParam(keys) })
  const [allChips, setAllChips] = useState(false)
  const CHIPS_SHOWN = 5   // a long list (e.g. 25 sent from Find areas) folds to its first few and "+N"
  const [title, setTitle] = useState<Element | null>(null)

  useEffect(() => writeJSON(HIDE_KEY(city.id), hidden), [hidden, city.id])
  useEffect(() => writeFilters(f), [f])
  useEffect(() => setTitle(document.querySelector('.page-head .title-row')), [])
  const set = (patch: Partial<Filters>) => setF((x) => ({ ...x, page: '1', ...patch }))

  const timeZone = city.timeZone ?? 'America/New_York'   // the city's own day (engine/cities.py timezone)
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone }).format(new Date())
  const daysSince = (d: string | null) => (d ? Math.round((Date.parse(today) - Date.parse(d)) / 86400000) : 0)

  // area tiers as Find areas ranks them for the visitor's goal and weights; none where Find areas ranks nothing (lib/period.ts tiersShown)
  const tierOn = tiersShown(city)
  const goalTiers = useListingTiers(city, areasDoc?.areas, areasDoc?.through, tierOn)
  const { tiers, tierTip, naTip } = goalTiers

  const hiddenSet = useMemo(() => new Set(hidden), [hidden])
  const hiddenCount = (data?.cards ?? []).filter((c) => hiddenSet.has(c.id)).length
  // the filter fields only: paging and opening a home must not re-filter (and so re-pin the map)
  const { min: fMin, max: fMax, beds: fBeds, baths: fBaths, tier: fTier, cond: fCond, est: fEst, sort: fSort } = f
  // the areas filter: the chosen chips, plus the watchlist when its toggle is on
  const watchOn = f.watch === '1'
  const areaSet = useMemo(() => {
    const keys = [...areaKeys, ...(watchOn ? watchlist : [])]
    return keys.length || watchOn ? new Set(keys) : null
  }, [areaKeys, watchOn, watchlist])
  const filtered = useMemo(() => {
    const f = { min: fMin, max: fMax, beds: fBeds, baths: fBaths, tier: fTier, cond: fCond, est: fEst, sort: fSort }
    const min = +f.min || 0, max = +f.max || Infinity
    const tierMax = f.tier ? TIERS.indexOf(f.tier as Tier) : 4
    const out = (data?.cards ?? []).filter((c) => {
      if (!showHidden && hiddenSet.has(c.id)) return false
      if (areaSet && !(c.area && areaSet.has(c.area.key))) return false
      if ((f.min || f.max) && (c.price == null || c.price < min || c.price > max)) return false
      if (f.beds && !((c.facts.beds ?? -1) >= +f.beds)) return false
      if (f.baths && !((c.facts.baths ?? -1) >= +f.baths)) return false
      if (f.tier && tierOn) { const t = c.area && tiers.get(c.area.key); if (!t || TIERS.indexOf(t) > tierMax) return false }
      if (f.cond === 'defects' && !clearCount(c.photo)) return false   // clear findings only (lib/findings.ts)
      if (f.cond === 'asis' && !hasSignal(c, 'as_is', 'needs_work', 'investor_special')) return false
      if (f.cond === 'renovated' && !hasSignal(c, 'renovated', 'new_construction')) return false
      if (f.cond === 'none' && c.photo) return false
      if (f.est && !(c.price && c.estimate?.position === f.est)) return false
      return true
    })
    const by = {
      new: (a: Card, b: Card) => (b.date ?? '').localeCompare(a.date ?? ''),
      old: (a: Card, b: Card) => (a.date ?? '').localeCompare(b.date ?? ''),
      plo: (a: Card, b: Card) => (a.price ?? Infinity) - (b.price ?? Infinity),
      phi: (a: Card, b: Card) => (b.price ?? -1) - (a.price ?? -1),
      // only homes asking below the usual range are ranked; the rest follow, newest first
      below: (a: Card, b: Card) => {
        const g = (c: Card) => (c.price && c.estimate?.position === 'under' ? c.estimate.vsPct ?? 0 : Infinity)
        return g(a) - g(b) || (b.date ?? '').localeCompare(a.date ?? '')
      },
    }[f.sort] ?? (() => 0)
    return out.sort(by)
  }, [data, fMin, fMax, fBeds, fBaths, fTier, fCond, fEst, fSort, tiers, tierOn, hiddenSet, showHidden, areaSet])

  const pages = Math.max(1, Math.ceil(filtered.length / PER_PAGE))
  const page = Math.min(pages, Math.max(1, +f.page || 1))
  const cards = useMemo(() => filtered.slice((page - 1) * PER_PAGE, page * PER_PAGE), [filtered, page])
  const onPage = useMemo(() => new Set(cards.map((c) => c.id)), [cards])
  const pins: ListingPin[] = useMemo(() => {
    const all = filtered.filter((c) => c.lat != null && c.lon != null).map((c) => ({
      id: c.id, lat: c.lat!, lon: c.lon!, label: c.price ? pinLabel(c.price) : '?', age: ageClass(daysSince(c.date)),
      tip: `Asking ${c.price ? money(c.price) : 'not given'} · ${c.address ?? ''}`, dim: !onPage.has(c.id),
    }))
    return [...all.filter((p) => !p.dim), ...all.filter((p) => p.dim)]   // the page's pins are labelled first
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtered, onPage, today])

  const goPage = (p: number) => {
    setF((x) => ({ ...x, page: String(p) }))
    requestAnimationFrame(() => listRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' }))
  }
  const pick = (id: string) => {
    const i = filtered.findIndex((c) => c.id === id)
    if (i >= 0 && Math.floor(i / PER_PAGE) + 1 !== page) setF((x) => ({ ...x, page: String(Math.floor(i / PER_PAGE) + 1) }))
    setPicked(id)
    setTimeout(() => listRef.current?.querySelector(`[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 50)
  }
  const toggleHide = (id: string) => setHidden((h) => (h.includes(id) ? h.filter((x) => x !== id) : [...h, id]))
  const active = hover ?? picked

  // the detail panel: ?home=<id> in the hash, pushed so Back closes it
  const pushed = useRef(false)
  const openHome = (id: string) => {
    if (!f.home) {
      try { history.pushState(null, '', hashFor({ ...readFilters(), home: id })); pushed.current = true } catch { /* no history: Close still works */ }
    }
    setF((x) => ({ ...x, home: id }))
    setPicked(id)
  }
  const closeHome = () => {
    if (pushed.current) { pushed.current = false; history.back() } else setF((x) => ({ ...x, home: '' }))
  }
  useEffect(() => {
    // Back/Forward: re-read the hash; keep the scroll position the app resets on a hash change
    const pop = () => { const y = window.scrollY; pushed.current = false; setF(readFilters()); requestAnimationFrame(() => window.scrollTo(0, y)) }
    window.addEventListener('popstate', pop)
    return () => window.removeEventListener('popstate', pop)
  }, [])
  const openCard = (data?.cards ?? []).find((c) => c.id === f.home)

  const badge = title && data ? createPortal(<span className="lc-count" aria-label={`${filtered.length} homes`} >{filtered.length}</span>, title) : null
  if (!data) return <section className="card"><p className="muted">{city.hasListings === false ? `No listings for ${city.name} yet.` : error ? 'Listings could not be loaded.' : 'Loading listings…'}</p></section>

  const tested = data.model != null          // a tested price model (Philadelphia); elsewhere area figures only
  // a place with no estimate for any home (San Francisco, Alameda County): no "No estimate" chip on every card
  const priced = tested || data.cards.some((c) => c.estimate)
  const cardProps = { city, tiers, tierTip, naTip, ramp, daysSince, hiddenSet, toggleHide, photoCity: data.photoTagging, onOpen: openHome, priced }
  const sorts = tested ? [...SORTS, BELOW_SORT] : SORTS
  const activeCount = (['min', 'max', 'beds', 'baths', 'tier', 'cond', 'est', 'areas'] as const).filter((k) => f[k] && (k !== 'tier' || tierOn)).length + (watchOn ? 1 : 0)

  return <div className="lc">
    {badge}
    <section className="card lc-controls">
      <div className="lc-bar">
        <button className={`ghost small lc-drawer-btn ${drawer ? 'on' : ''}`} aria-expanded={drawer} onClick={() => setDrawer(!drawer)}>
          Filters{activeCount ? ` (${activeCount})` : ''}</button>
        <div className="segmented lc-toggle" role="group" aria-label="View">
          {(['list', 'map'] as const).map((v) => <button key={v} className={view === v ? 'on' : ''} aria-pressed={view === v} onClick={() => setView(v)}>{v === 'list' ? 'List' : 'Map'}</button>)}
        </div>
        {(activeCount > 0 || hiddenCount > 0) && <span className="lc-small muted lc-clear">
          {activeCount > 0 && <button className="lc-link" onClick={() => setF({ ...DEFAULTS, sort: f.sort })}>Clear filters</button>}
          {activeCount > 0 && hiddenCount > 0 && ' · '}
          {hiddenCount > 0 && <>Hidden ({hiddenCount}) · <button className="lc-link" onClick={() => setShowHidden(!showHidden)}>{showHidden ? 'hide' : 'show'}</button></>}
        </span>}
        <label className="lc-f lc-sort"><span>Sort</span>
          <select value={f.sort} onChange={(e) => set({ sort: e.target.value })}>{sorts.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
      </div>
      <div className={`lc-filters ${drawer ? 'open' : ''}`}>
        <label className="lc-f"><span>Price</span>
          <span className="lc-range">
            <input inputMode="numeric" placeholder="Min" value={f.min} aria-label="Minimum asking price" onChange={(e) => set({ min: e.target.value.replace(/\D/g, '') })} />
            <span>–</span>
            <input inputMode="numeric" placeholder="Max" value={f.max} aria-label="Maximum asking price" onChange={(e) => set({ max: e.target.value.replace(/\D/g, '') })} />
          </span></label>
        <label className="lc-f"><span>Beds</span>
          <select value={f.beds} onChange={(e) => set({ beds: e.target.value })}><option value="">Any</option>{[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}+</option>)}</select></label>
        <label className="lc-f"><span>Baths</span>
          <select value={f.baths} onChange={(e) => set({ baths: e.target.value })}><option value="">Any</option>{[1, 2, 3].map((n) => <option key={n} value={n}>{n}+</option>)}</select></label>
        {tierOn && <label className="lc-f"><span>Area tier</span>
          <select value={f.tier} onChange={(e) => set({ tier: e.target.value })}><option value="">Any</option>
            {TIERS.slice(0, 4).map((t, i) => <option key={t} value={t}>{i ? `${t} or better` : 'S only'}</option>)}</select></label>}
        <label className="lc-f"><span>Condition</span>
          <select value={f.cond} onChange={(e) => set({ cond: e.target.value })}><option value="">Any</option>
            {data.photoTagging && <option value="defects">Findings in photos</option>}
            <option value="asis">As-is or needs work (per listing)</option><option value="renovated">Renovated or new (per listing)</option>
            {data.photoTagging && <option value="none">Photos not analysed</option>}</select></label>
        {tested && <label className="lc-f"><span>Usual range</span>
          <select value={f.est} onChange={(e) => set({ est: e.target.value })}><option value="">Any</option>
            <option value="in">Inside</option><option value="under">Below</option>
            <option value="over">Above</option></select></label>}
      </div>
      <div className="lc-areas" aria-label={`${city.areaNoun}s`}>
        {(watchlist.length > 0 || watchOn) && <button className={`f-chip lc-watch ${watchOn ? 'on' : ''}`} aria-pressed={watchOn} onClick={() => set({ watch: watchOn ? '' : '1' })}>
          ★ My watchlist ({watchlist.length})</button>}
        {(allChips || areaKeys.length <= CHIPS_SHOWN + 1 ? areaKeys : areaKeys.slice(0, CHIPS_SHOWN)).map((k) => {
          const name = areasDoc?.areas.find((a) => a.key === k)?.name ?? data.cards.find((c) => c.area?.key === k)?.area?.name ?? k.split('|')[0]
          return <button key={k} className="f-chip on lc-achip" title="Remove" aria-label={`Remove ${name}`} onClick={() => setAreas(areaKeys.filter((x) => x !== k))}>{name}<span aria-hidden="true">×</span></button>
        })}
        {areaKeys.length > CHIPS_SHOWN + 1 && <button className="f-chip lc-more-chip" aria-expanded={allChips} onClick={() => setAllChips(!allChips)}>
          {allChips ? 'Less' : `+${areaKeys.length - CHIPS_SHOWN}`}</button>}
        <AreaAdd noun={city.areaNoun} chosen={areaKeys} onAdd={(k) => setAreas([...areaKeys, k])}
          options={(areasDoc?.areas ?? []).map((a) => ({ key: a.key, name: a.name, n: data.cards.filter((c) => c.area?.key === a.key).length }))} />
        {areaKeys.length > 0 && <button className="lc-link" onClick={() => setAreas([])}>Clear</button>}
      </div>
      {tierOn && areasDoc && <ListingGoal t={goalTiers} cityName={city.name} />}
    </section>

    <div className={`lc-split view-${view}`}>
      <div className="lc-mapcol">
        {mapOn && <Suspense fallback={<div className="map lc-map" style={{ height: 'var(--lc-map-h)' }} />}>
          <ListingsMap center={city.center} zoom={city.zoom} pins={pins} active={active} focus={picked} onHover={setHover} onPick={(id) => { pick(id); openHome(id) }}
            height="var(--lc-map-h)" visible={view === 'map'} fitKey={`${f.areas}|${watchOn}`} />
        </Suspense>}
        <div className="map-legend lc-legend" aria-label="Pin style by days on market">
          <span><i className="lc-pin a0">$</i>&lt; 30 days</span><span><i className="lc-pin a1">$</i>30–90</span><span><i className="lc-pin a2">$</i>90+</span>
          <span><i className="lc-pin a0 off dot" />other pages</span>
        </div>
      </div>
      <div className="lc-list" ref={listRef}>
        {cards.map((c) => <ListingCard key={c.id} c={c} on={c.id === active} onHover={setHover} {...cardProps} />)}
        {!cards.length && <p className="muted">No homes match.</p>}
        {pages > 1 && <Pager page={page} pages={pages} go={goPage} />}
      </div>
    </div>

    {openCard && <ListingPanel c={openCard} city={city} area={areasDoc?.areas.find((a) => a.key === openCard.area?.key) ?? null}
      areas={areasDoc?.areas ?? []} tier={openCard.area ? tiers.get(openCard.area.key) : undefined} tierTip={tierTip} tierGoal={goalTiers.label} naTip={openCard.area ? naTip(openCard.area.key) : null} ramp={ramp}
      cityGrowth={data.cityFigures?.growth1 ?? null} photoCity={data.photoTagging} priced={priced} hidden={hiddenSet.has(openCard.id)}
      daysSince={daysSince} onHide={() => toggleHide(openCard.id)} onClose={closeHome} />}
  </div>
}

/** "+ Neighborhood": a small searchable list of areas, with how many homes each has listed. */
function AreaAdd({ noun, options, chosen, onAdd }: { noun: string; options: { key: string; name: string; n: number }[]; chosen: string[]; onAdd: (key: string) => void }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const out = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('pointerdown', out)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('pointerdown', out); document.removeEventListener('keydown', esc) }
  }, [open])
  const needle = q.trim().toLowerCase()
  const list = options.filter((o) => !chosen.includes(o.key) && (!needle || `${o.name} ${o.key}`.toLowerCase().includes(needle)))
    .sort((a, b) => a.name.localeCompare(b.name))
  return <div className="lc-add" ref={box}>
    <button className="ghost small" aria-expanded={open} onClick={() => { setOpen(!open); setQ('') }}>+ {noun}</button>
    {open && <div className="lc-add-pop">
      <input autoFocus placeholder="Search" value={q} aria-label={`Search ${noun.toLowerCase()}s`} onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && list[0]) { onAdd(list[0].key); setOpen(false) } }} />
      <ul role="listbox">
        {list.map((o) => <li key={o.key}><button className={o.n ? '' : 'none'} onClick={() => { onAdd(o.key); setOpen(false) }}>
          <span>{o.name}</span><span className="muted">{o.n}</span></button></li>)}
        {!list.length && <li className="muted lc-add-empty">No match</li>}
      </ul>
    </div>}
  </div>
}

function Pager({ page, pages, go }: { page: number; pages: number; go: (p: number) => void }) {
  const nums = [...new Set([1, page - 1, page, page + 1, pages].filter((n) => n >= 1 && n <= pages))].sort((a, b) => a - b)
  return <nav className="lc-pager" aria-label="Pages">
    <button className="ghost small" disabled={page <= 1} onClick={() => go(page - 1)}>‹ Prev</button>
    {nums.map((n, i) => <span key={n} className="lc-pager-n">
      {i > 0 && n - nums[i - 1] > 1 && <span className="muted">…</span>}
      <button className={`ghost small ${n === page ? 'on' : ''}`} aria-current={n === page ? 'page' : undefined} onClick={() => go(n)}>{n}</button>
    </span>)}
    <button className="ghost small" disabled={page >= pages} onClick={() => go(page + 1)}>Next ›</button>
  </nav>
}

// ---- one card ----
interface CardProps {
  onOpen: (id: string) => void
  c: Card; on: boolean; onHover: (id: string | null) => void
  city: City; tiers: Map<string, Tier>; tierTip: (t: Tier) => string; naTip: (key: string) => string | null; ramp: ReturnType<typeof useRamp>; daysSince: (d: string | null) => number
  hiddenSet: Set<string>; toggleHide: (id: string) => void; photoCity: boolean; priced: boolean
}

function ListingCard({ c, on, onHover, city, tiers, tierTip, naTip, ramp, daysSince, hiddenSet, toggleHide, photoCity, onOpen, priced }: CardProps) {
  const t = c.area ? tiers.get(c.area.key) : undefined
  const isHidden = hiddenSet.has(c.id)
  const stale = c.lastSeen && daysSince(c.lastSeen) > STALE_DAYS
  const e = modelEstimate(c)
  // the tier and neighbourhood: right-aligned under the estimate; on a phone, under the address (.lk-area-l). The tier
  // square (or N/A where the area is not ranked) is a tip beside the link, never inside it
  const na = c.area && !t ? naTip(c.area.key) : null
  const square = t ? <InfoTip tip={tierTip(t)} label={`Tier ${t}`}><span className="f-tier" style={tierStyle(t, ramp)}>{t}</span></InfoTip>
    : na ? <InfoTip tip={na} label="Tier not available"><span className="f-tier na">N/A</span></InfoTip> : null
  const areaLink = (cls: string) => c.area && <span className={`lk-area ${cls}`}>
    {square}
    <a href={`#/${city.id}/areas?area=${encodeURIComponent(c.area.key)}`} title={`${city.areaNoun}: ${c.area.name}. Detailed view`}>
      <span className="lk-area-name">{c.area.name}</span><i aria-hidden="true">›</i></a></span>
  return <article className={`lc-card ${on ? 'on' : ''} ${isHidden ? 'is-hidden' : ''}`} data-id={c.id}
    onMouseEnter={() => onHover(c.id)} onMouseLeave={() => onHover(null)}
    onClick={(ev) => { if (!(ev.target as HTMLElement).closest('a, button, input, select, .info-trig')) onOpen(c.id) }}>
    <div className="lc-top">
      <div className="lc-top-l">
        <div className="lc-price-row">
          <div className="lc-price"><small>Asking</small> {c.price ? money(c.price) : 'not given'}</div>
          <LastSoldBadge c={c} cityId={city.id} />
        </div>
        {stale && <div className="muted lc-small">Last seen {shortDate(c.lastSeen!)}</div>}
        <div className="lc-addr"><button className="lc-open" onClick={() => onOpen(c.id)}>{c.address ?? 'Address not given'}</button>
          <a className="lc-ext" href={safeUrl(c.url)} target="_blank" rel="noopener noreferrer" title={`Open on ${c.links[0]?.source ?? 'the publisher'}`} aria-label="Open the publisher's listing">↗</a></div>
        {areaLink('lk-area-l')}
        <FactsLine c={c} />
      </div>
      <div className="lk-right">
        {(priced || e) && <Headline c={c} />}
        {areaLink('lk-area-r')}
        <span className="muted lc-small lc-listed" title={c.date ? `Listed ${shortDate(c.date)}` : undefined}>{c.date ? `Listed ${ago(daysSince(c.date))}` : 'List date not given'}</span>
      </div>
    </div>
    {e && <RangeBar e={e} price={c.price!} />}
    {e?.kind === 'condo' && <div className="muted lc-small">{CONDO_BASIS}</div>}
    {c.summary ? <div className="lc-summary look-a"><span className="lc-summary-k">Listing summary</span>
      <p title={c.summary}>{c.summary}</p></div>
      : <SummaryReason r={summaryReason(c.summaryNone)} />}
    {photoCity && <div className={`lc-summary look-a ${c.photo && clearCount(c.photo) ? '' : 'none'}`}><span className="lc-summary-k">Photo findings</span>
      {c.photo ? <Photos c={c} /> : <ReasonLine r={photoReason(c.photoNone)} />}</div>}
    <div className="lc-foot">
      <span className="lc-small">{c.links.map((l, i) => <span key={l.url}>{i ? ' · ' : ''}<a href={safeUrl(l.url)} target="_blank" rel="noopener noreferrer">{l.source ?? 'Listing'} ↗</a></span>)}</span>
      <button className="lc-link" onClick={() => toggleHide(c.id)}>{isHidden ? 'Unhide' : 'Hide'}</button>
    </div>
  </article>
}

/** Why a section is empty: a muted line; a permanent reason with more to say has a dotted underline and a tip. A
 *  `result` (what the reader found) is set like a summary, not muted. */
function ReasonLine({ r }: { r: Reason }) {
  return <p className={`${r.result ? '' : 'muted '}lc-why${r.pending ? ' is-pending' : ''}`}>
    {r.tip ? <InfoTip tip={r.tip} className="lc-sold-why" label={`${r.text} ${r.tip}`}>{r.text}</InfoTip> : r.text}</p>
}
function SummaryReason({ r }: { r: Reason }) {
  return <div className={`lc-summary look-a${r.result ? '' : ' none'}`}><span className="lc-summary-k">Listing summary</span>
    <ReasonLine r={r} /></div>
}

function Photos({ c }: { c: Card }) {
  const p = c.photo!
  const href = safeUrl(p.creditUrl ?? c.url)
  const credit = p.credit ?? c.source ?? 'the publisher'
  // the card counts and shows clear findings only; low-confidence ones are in the panel, on request
  const n = clearCount(p)
  const crops = clearCrops(p.crops)
  return <div className="lc-photos">
    <span className={`lc-small ${n ? '' : 'muted'}`} title={PHOTO_METHOD}>{n ? seenCount(n) : NONE_SEEN}</span>
    {hasClearInconsistency(p) && <OddMark tip={ODD_CARD} />}
    {crops.length > 0 && <span className="lc-crops">
      {crops.slice(0, 5).map((x) => <a key={x.src} href={href} target="_blank" rel="noopener noreferrer" title={`${x.label}. Crop of a ${credit} photo; opens the listing.`}>
        <CropImage src={x.src} alt={`${x.label}, seen in a listing photo`} mark={x.mark} point={x.point} cover /></a>)}
      {crops.length > 5 && <a className="lc-more" href={href} target="_blank" rel="noopener noreferrer" title={`More crops of ${credit} photos; opens the listing.`}>+{crops.length - 5}</a>}
    </span>}
  </div>
}

// ---- the headline number and its breakdown (an instant popover on hover, focus or tap) ----
function Headline({ c }: { c: Card }) {
  const e = modelEstimate(c)
  if (!e) return <div className="lc-head-num">
    <InfoTip tip={c.noEstimate} label={c.noEstimate ? `No estimate: ${c.noEstimate}` : undefined}><span className="lc-score none"><b>No estimate</b></span></InfoTip>
  </div>
  return <div className="lc-head-num">
    <InfoTip tip={<Breakdown c={c} e={e} />} tipClass="lc-est-tip" label={estimateLabel(e)}><EstChip e={e} price={c.price!} /></InfoTip>
  </div>
}
