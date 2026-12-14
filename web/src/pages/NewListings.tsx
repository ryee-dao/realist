import '../styles/finder.css'
import '../styles/listing-cards.css'
import { lazy, memo, Suspense, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Areas, City, useData } from '../lib/data'
import { Fifth, FIFTH_MIN_POOL, FIFTH_WORDS } from '../lib/grades'
import { ListingGoal, useListingFifths } from '../components/ListingGoal'
import { Fifths } from '../components/Fifths'
import { rankShown } from '../lib/period'
import type { ListingPin } from '../components/ListingsMap'
import ListingPanel from '../components/ListingPanel'
import { askPos, Breakdown, Card, CardsDoc, CONDO_BASIS, CropImage, EstChip, estimateLabel, FactsLine, modelEstimate, money, NONE_SEEN, OddMark, PHOTO_METHOD, POS_WORDS, RangeBar, ReasonLine, RecordLine, seenCount, shortDate } from '../components/listingParts'
import { clearCount, clearCrops, hasClearInconsistency, ODD_CARD } from '../lib/findings'
import { InfoTip } from '../components/InfoTip'
import { photoReason, Reason, summaryReason } from '../lib/reasons'
import { headlineOf } from '../lib/headline'
import { recordsCompared } from '../lib/recordLine'
import { Lot, LotDrawing, useLots } from '../components/LotDrawing'
import { LastSoldBadge } from '../components/LastSold'
import { safeUrl } from '../lib/safeUrl'
import { areasFromParam, areasParam, useWatchlist } from '../lib/areaPick'
import { sameExcept } from '../lib/sameProps'
import { cityToday, daysBetween, DEFAULTS, Filters, hashFor, listedAgo, pinLabel, readFilters, writeFilters } from '../lib/listingFilters'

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
// ---- filters and sort, kept in the hash query (lib/listingFilters.ts) ----
const SORTS = [['new', 'Newest'], ['old', 'Oldest'], ['plo', 'Price: low to high'], ['phi', 'Price: high to low']]
/** Only where the price model is tested (Philadelphia): homes asking below the usual range first. */
const BELOW_SORT = ['below', 'Below range first']

// The map (and Leaflet) loads as its own chunk. On a phone the page opens on the list with the map hidden, so the
// map is only made once Map is first chosen; where it shows beside the list, its chunk starts loading straight away.
const PHONE = '(max-width: 760px)'   // the breakpoint where styles/listing-cards.css stacks the map and list
const loadMap = () => import('../components/ListingsMap')
const ListingsMap = lazy(loadMap)
if (!window.matchMedia(PHONE).matches) loadMap().catch(() => {})

const ageClass =(days: number): 0 | 1 | 2 => (days < 30 ? 0 : days < 90 ? 1 : 2)
const hasSignal = (c: Card, ...names: string[]) => names.some((n) => c.signals?.includes(n))

export default function NewListings({ city }: { city: City }) {
  const { data, error } = useData<CardsDoc>(`${city.id}/listing-cards.json`)
  const { data: areasDoc } = useData<Areas>(`${city.id}/areas.json`)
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
  const today = cityToday(timeZone)
  const daysSince = useCallback((d: string | null) => (d ? daysBetween(today, d) : 0), [today])   // the same function all day (LedgerRow's memo)

  // area fifths as Find areas ranks them for the visitor's goal and weights; none where Find areas ranks nothing (lib/period.ts rankShown)
  const rankOn = rankShown(city)
  const goalFifths = useListingFifths(city, areasDoc?.areas, areasDoc?.through, rankOn)
  const { fifths, n: rankN, fifthTip, naTip } = goalFifths
  // the area-rank filter only where fifths mean something: five or more areas ranked (lib/grades.ts FIFTH_MIN_POOL)
  const tierOn = rankOn && rankN >= FIFTH_MIN_POOL
  const lots = useLots(data ? city.id : null)   // the lot drawings: fetched once the list is there

  const hiddenSet = useMemo(() => new Set(hidden), [hidden])
  // homes listed per area, for the "+ Neighborhood" list: one pass over the cards, not one per area on every hover
  const perArea = useMemo(() => {
    const n = new Map<string, number>()
    for (const c of data?.cards ?? []) if (c.area) n.set(c.area.key, (n.get(c.area.key) ?? 0) + 1)
    return n
  }, [data])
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
    const fifthMax = +f.tier || 5   // the `tier` link field holds the fifth: '1' to '4', that fifth or better (lib/listingFilters.ts)
    const out = (data?.cards ?? []).filter((c) => {
      if (!showHidden && hiddenSet.has(c.id)) return false
      if (areaSet && !(c.area && areaSet.has(c.area.key))) return false
      if ((f.min || f.max) && (c.price == null || c.price < min || c.price > max)) return false
      if (f.beds && !((c.facts.beds ?? -1) >= +f.beds)) return false
      if (f.baths && !((c.facts.baths ?? -1) >= +f.baths)) return false
      if (f.tier && tierOn) { const t = c.area && fifths.get(c.area.key); if (!t || t > fifthMax) return false }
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
  }, [data, fMin, fMax, fBeds, fBaths, fTier, fCond, fEst, fSort, fifths, tierOn, hiddenSet, showHidden, areaSet])

  const pages = Math.max(1, Math.ceil(filtered.length / PER_PAGE))
  const page = Math.min(pages, Math.max(1, +f.page || 1))
  const cards = useMemo(() => filtered.slice((page - 1) * PER_PAGE, page * PER_PAGE), [filtered, page])
  const onPage = useMemo(() => new Set(cards.map((c) => c.id)), [cards])
  const pins: ListingPin[] = useMemo(() => {
    const all = filtered.filter((c) => c.lat != null && c.lon != null).map((c) => ({
      id: c.id, lat: c.lat!, lon: c.lon!, label: c.price ? pinLabel(c.price) : '?', age: ageClass(daysSince(c.date)),
      tip: `Asking ${c.price ? money(c.price) : 'not given'}, ${c.address ?? ''}`, dim: !onPage.has(c.id),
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
  // the city-record line on every row only where the city's homes are compared at all; else one note above the list
  const compared = recordsCompared(data.cards)
  const cardProps = { city, fifths, rankN, fifthTip, naTip, daysSince, hiddenSet, toggleHide, photoCity: data.photoTagging, onOpen: openHome, priced, compared }
  // the goal is named once, in the area column's heading; the fifths' tips name it again
  const goalWords = goalFifths.label === 'Custom' ? 'your custom weights' : goalFifths.label.toLowerCase()
  const areaHead = tierOn ? `Area, match for ${goalWords}` : 'Area'
  const sorts = tested ? [...SORTS, BELOW_SORT] : SORTS
  // the active filters as removable chips: [key, label, clear]
  const areaName = (k: string) => areasDoc?.areas.find((a) => a.key === k)?.name ?? data.cards.find((c) => c.area?.key === k)?.area?.name ?? k.split('|')[0]
  const COND: Record<string, string> = { defects: 'Findings in photos', asis: 'As-is or needs work', renovated: 'Renovated or new', none: 'Photos not analysed' }
  const EST: Record<string, string> = { in: 'Inside likely range', under: 'Below likely range', over: 'Above likely range' }
  const k$ = (v: string) => `$${Math.round(+v / 1000).toLocaleString('en-US')}k`
  const chips: [string, string, () => void][] = [
    ...(f.min || f.max ? [['price', f.min && f.max ? `${k$(f.min)}–${k$(f.max)}` : f.min ? `From ${k$(f.min)}` : `Up to ${k$(f.max)}`, () => set({ min: '', max: '' })] as [string, string, () => void]] : []),
    ...(f.beds ? [['beds', `${f.beds}+ beds`, () => set({ beds: '' })] as [string, string, () => void]] : []),
    ...(f.baths ? [['baths', `${f.baths}+ baths`, () => set({ baths: '' })] as [string, string, () => void]] : []),
    ...(f.tier && tierOn ? [['tier', `Area rank: ${FIFTH_WORDS[+f.tier as Fifth]}${f.tier === '1' ? ' only' : ' or better'}`, () => set({ tier: '' })] as [string, string, () => void]] : []),
    ...(f.cond ? [['cond', COND[f.cond] ?? f.cond, () => set({ cond: '' })] as [string, string, () => void]] : []),
    ...(f.est ? [['est', EST[f.est] ?? f.est, () => set({ est: '' })] as [string, string, () => void]] : []),
    ...(watchOn ? [['watch', 'My watchlist', () => set({ watch: '' })] as [string, string, () => void]] : []),
    ...(allChips || areaKeys.length <= CHIPS_SHOWN + 1 ? areaKeys : areaKeys.slice(0, CHIPS_SHOWN)).map((k) => [`a:${k}`, areaName(k), () => setAreas(areaKeys.filter((x) => x !== k))] as [string, string, () => void]),
    ...(areaKeys.length > CHIPS_SHOWN + 1 && !allChips ? [['more', `+${areaKeys.length - CHIPS_SHOWN} more`, () => setAllChips(true)] as [string, string, () => void]] : []),
  ]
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
        <label className="lc-f lc-sort"><span className="sr-only">Sort</span>
          <select value={f.sort} aria-label="Sort" onChange={(e) => set({ sort: e.target.value })}>{sorts.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
      </div>
      {/* the filters in force, each removable; the controls themselves stay behind "Filters" */}
      {(chips.length > 0 || hiddenCount > 0) && <div className="lc-active">
        {chips.map(([k, label, clear]) => <button key={k} className="f-chip on lc-achip" aria-label={`Remove ${label}`} onClick={clear}>{label}<span aria-hidden="true">×</span></button>)}
        {chips.length > 1 && <button className="lc-link" onClick={() => setF({ ...DEFAULTS, sort: f.sort })}>Clear all</button>}
        {hiddenCount > 0 && <span className="lc-small muted">{hiddenCount} hidden, <button className="lc-link" onClick={() => setShowHidden(!showHidden)}>{showHidden ? 'hide' : 'show'}</button></span>}
      </div>}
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
        {tierOn && <label className="lc-f"><span>Area rank</span>
          <select value={f.tier} onChange={(e) => set({ tier: e.target.value })}><option value="">Any</option>
            <option value="1">Top fifth only</option><option value="2">Upper fifth or better</option>
            <option value="3">Middle fifth or better</option><option value="4">Lower fifth or better</option></select></label>}
        <label className="lc-f"><span>Condition</span>
          <select value={f.cond} onChange={(e) => set({ cond: e.target.value })}><option value="">Any</option>
            {data.photoTagging && <option value="defects">Findings in photos</option>}
            <option value="asis">As-is or needs work (per listing)</option><option value="renovated">Renovated or new (per listing)</option>
            {data.photoTagging && <option value="none">Photos not analysed</option>}</select></label>
        {tested && <label className="lc-f"><span>Likely range</span>
          <select value={f.est} onChange={(e) => set({ est: e.target.value })}><option value="">Any</option>
            <option value="in">Inside</option><option value="under">Below</option>
            <option value="over">Above</option></select></label>}
        <div className="lc-areas" aria-label={`${city.areaNoun}s`}>
          <AreaAdd noun={city.areaNoun} chosen={areaKeys} onAdd={(k) => setAreas([...areaKeys, k])}
            options={(areasDoc?.areas ?? []).map((a) => ({ key: a.key, name: a.name, n: perArea.get(a.key) ?? 0 }))} />
          {(watchlist.length > 0 || watchOn) && <button className={`f-chip lc-watch ${watchOn ? 'on' : ''}`} aria-pressed={watchOn} onClick={() => set({ watch: watchOn ? '' : '1' })}>
            ★ My watchlist ({watchlist.length})</button>}
        </div>
      </div>
      {rankOn && areasDoc && <ListingGoal t={goalFifths} cityName={city.name} />}
    </section>

    <div className={`lc-split view-${view}`}>
      <div className="lc-mapcol map-pane">
        {mapOn && <Suspense fallback={<div className="map lc-map" style={{ height: 'var(--lc-map-h)' }} />}>
          <ListingsMap center={city.center} zoom={city.zoom} pins={pins} active={active} focus={picked} onHover={setHover} onPick={(id) => { pick(id); openHome(id) }}
            height="var(--lc-map-h)" visible={view === 'map'} fitKey={`${f.areas}|${watchOn}`} />
        </Suspense>}
        <div className="map-legend lc-legend over" aria-label="Pin style by days on market">
          <span><i className="lc-pin a0">$</i>&lt; 30 days</span><span><i className="lc-pin a1">$</i>30–90</span><span><i className="lc-pin a2">$</i>90+</span>
          <span><i className="lc-pin a0 off dot" />other pages</span>
        </div>
      </div>
      <div className="lc-list" ref={listRef}>
        {!compared && <p className="muted lc-small lg-note">Listings here are not checked against city records.</p>}
        <div className="lg-head lg-grid" aria-hidden="true"><span className="g-lot">Lot</span><span className="g-ask">Asking</span>
          <span className="g-home">Home</span><span className="g-area">{areaHead}</span>
          <span className="g-est">{priced ? 'Asking against estimate' : 'Listed'}</span></div>
        {cards.map((c) => <LedgerRow key={c.id} c={c} lot={lots?.lots[c.id]} lotBox={lots?.box} on={c.id === active} onHover={setHover} {...cardProps} />)}
        {!cards.length && <p className="muted lg-empty">No homes match.</p>}
        {pages > 1 && <Pager page={page} pages={pages} go={goPage} />}
      </div>
    </div>

    {openCard && <ListingPanel c={openCard} city={city} area={areasDoc?.areas.find((a) => a.key === openCard.area?.key) ?? null}
      areas={areasDoc?.areas ?? []} fifth={openCard.area ? fifths.get(openCard.area.key) : undefined} n={rankN} fifthTip={fifthTip} naTip={openCard.area ? naTip(openCard.area.key) : null}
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
    <button className="ghost small" disabled={page <= 1} onClick={() => go(page - 1)}>Previous</button>
    {nums.map((n, i) => <span key={n} className="lc-pager-n">
      {i > 0 && n - nums[i - 1] > 1 && <span className="muted">…</span>}
      <button className={`ghost small ${n === page ? 'on' : ''}`} aria-current={n === page ? 'page' : undefined} onClick={() => go(n)}>{n}</button>
    </span>)}
    <button className="ghost small" disabled={page >= pages} onClick={() => go(page + 1)}>Next</button>
  </nav>
}

// ---- one row of the ledger ----
interface RowProps {
  onOpen: (id: string) => void
  c: Card; lot: Lot | undefined; lotBox: [number, number] | undefined; on: boolean; onHover: (id: string | null) => void
  city: City; fifths: Map<string, Fifth>; rankN: number; fifthTip: (f: Fifth) => string; naTip: (key: string) => string | null; daysSince: (d: string | null) => number
  hiddenSet: Set<string>; toggleHide: (id: string) => void; photoCity: boolean; priced: boolean; compared: boolean
}

/** Left to right: the lot drawing, asking price, headline over the address, facts and city-record line, the area and
 *  its fifth, asking against the estimate, then "Detailed view" (the detail panel) and "More" (the listing links and
 *  Hide). A click elsewhere on the row opens or closes the summary in place, as does a click in the opened summary
 *  (not on a link or button, nor one that ends a text selection). The keyboard's way is a "Show summary" ("Show
 *  details" on a row with no written summary) button, hidden until it has focus. */
/** "More" on a row: "See listing 1", "See listing 2", ... (each a new tab, as the panel's listing links) and then Hide,
 *  in a small menu with the city menu's look and keys: arrows move; Escape or a link's click closes it and focus goes
 *  back to the button; Tab closes it and moves on from the button; a click outside closes it. Drawn over the page
 *  (fixed, from the button's place) so no row, the list's edge or the map covers it; it opens upward near the screen's foot and closes if the page scrolls. */
function RowMenu({ c, hidden, onHide }: { c: Card; hidden: boolean; onHide: () => void }) {
  const [at, setAt] = useState<{ right: number; top?: number; bottom?: number } | null>(null)
  const button = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)
  const id = useId()
  const open = at != null
  const items = () => [...(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])]
  const show = () => {
    const r = button.current!.getBoundingClientRect()
    const room = 48 * (c.links.length + 1) + 24
    setAt({ right: Math.max(8, window.innerWidth - r.right), ...(window.innerHeight - r.bottom < room ? { bottom: window.innerHeight - r.top + 4 } : { top: r.bottom + 4 }) })
    requestAnimationFrame(() => items()[0]?.focus())
  }
  const close = (refocus: boolean) => { setAt(null); if (refocus) button.current?.focus() }
  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent) => { if (!menu.current?.contains(e.target as Node) && !button.current?.contains(e.target as Node)) close(false) }
    const gone = () => close(false)
    document.addEventListener('pointerdown', away)
    window.addEventListener('scroll', gone, { passive: true }); window.addEventListener('resize', gone)
    return () => { document.removeEventListener('pointerdown', away); window.removeEventListener('scroll', gone); window.removeEventListener('resize', gone) }
  }, [open])   // eslint-disable-line react-hooks/exhaustive-deps
  const onKey = (e: React.KeyboardEvent) => {
    const list = items(), i = list.indexOf(document.activeElement as HTMLElement)
    if (e.key === 'Escape' && open) { e.preventDefault(); e.stopPropagation(); close(true) }
    else if (e.key === 'ArrowDown') { e.preventDefault(); if (!open) show(); else list[(i + 1) % list.length]?.focus() }
    else if (e.key === 'ArrowUp' && open) { e.preventDefault(); list[(i - 1 + list.length) % list.length]?.focus() }
    // Tab and Shift+Tab leave the menu for the control after or before "More" in the row (the menu sits at the end of
    // the page): focus goes back to the button first and the key's own move then starts from there
    else if (e.key === 'Tab' && open) { if (menu.current?.contains(document.activeElement)) button.current?.focus(); close(false) }
  }
  return <>
    <button ref={button} type="button" className="lg-act-btn lg-menu-btn" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => (open ? close(false) : show())} onKeyDown={onKey}>More</button>
    {open && createPortal(<div ref={menu} id={id} role="menu" aria-label="More for this home" className="lg-menu" onKeyDown={onKey}
      style={{ right: at.right, top: at.top, bottom: at.bottom }}>
      {c.links.map((l, i) => <a key={l.url} role="menuitem" href={safeUrl(l.url)} target="_blank" rel="noopener noreferrer" onClick={() => close(true)}>See listing {i + 1}</a>)}
      {c.links.length > 0 && <div role="separator" className="lg-menu-sep" />}
      <button type="button" role="menuitem" onClick={() => { close(true); onHide() }}>{hidden ? 'Unhide' : 'Hide'}</button>
    </div>, document.body)}
  </>
}

// A hover (a row's or a pin's) re-renders the page; each row draws again only when its own figures or state change, not
// for a fresh copy of a click or hover handler made by that render, so moving the pointer over the list or the map, or
// scrolling rows under it, stays cheap. The functions a row calls while drawing (fifthTip, naTip, daysSince) are kept
// identical by their makers while what they read is unchanged, and are compared like the rest: a new goal name, say,
// draws the rows' tips again
const LedgerRow = memo(LedgerRowView, sameExcept<RowProps>(['onHover', 'toggleHide', 'onOpen']))
function LedgerRowView({ c, lot, lotBox, on, onHover, city, fifths, rankN, fifthTip, naTip, daysSince, hiddenSet, toggleHide, photoCity, onOpen, priced, compared }: RowProps) {
  const [open, setOpen] = useState(false)
  const moreId = useId()
  const t = c.area ? fifths.get(c.area.key) : undefined
  const isHidden = hiddenSet.has(c.id)
  const stale = c.lastSeen && daysSince(c.lastSeen) > STALE_DAYS
  const e = modelEstimate(c)
  const pos = e ? askPos(e) : null
  // the fifth (or N/A where the area is not ranked) is a tip beside the link, never inside it
  const na = c.area && !t ? naTip(c.area.key) : null
  // what opens under the row: the summary, photo findings and the condo basis. With none of them there is nothing to
  // open. The listing links always sit in the row itself
  const more = !!c.summary || photoCity || e?.kind === 'condo'
  return <article className={`lg-row ${on ? 'on' : ''} ${isHidden ? 'is-hidden' : ''}`} data-id={c.id}
    onMouseEnter={() => onHover(c.id)} onMouseLeave={() => onHover(null)}
    onClick={(ev) => {
      if (!more || (ev.target as HTMLElement).closest('a, button, input, select, label, summary, .info-trig, [role="menu"]')) return
      if (window.getSelection()?.toString()) return   // the click that ends a text selection
      setOpen(!open)
    }}>
    <div className="lg-grid">
      <div className="g-lot"><LotDrawing lot={lot} box={lotBox} /></div>
      <div className="g-ask">
        <div className="lg-price"><span className="lg-k">Asking </span>{c.price ? money(c.price) : <span className="lg-none">not given</span>}</div>
        <LastSoldBadge c={c} cityId={city.id} />
        {stale && <div className="muted lc-small">Last seen {shortDate(c.lastSeen!)}</div>}
      </div>
      <div className="g-home">
        <h2 className="lg-headline">{headlineOf(c)}</h2>
        <button className="lc-open" onClick={() => onOpen(c.id)}>{c.address ?? 'Address not given'}</button>
        <FactsLine c={c} />
        {compared && <RecordLine c={c} />}
      </div>
      <div className="g-area">{c.area && <>
        <a href={`#/${city.id}/areas?area=${encodeURIComponent(c.area.key)}`} title={`${city.areaNoun}: ${c.area.name}. Detailed view`}>{c.area.name}</a>
        {t ? <Fifths fifth={t} n={rankN} tip={fifthTip(t)} />
          : na ? <InfoTip tip={na} label="Rank not available"><span className="fifths-na">N/A</span></InfoTip> : null}
      </>}</div>
      <div className="g-est">
        {e && <RangeBar e={e} price={c.price!} />}
        {(priced || e) && <div className="lg-est-line"><EstimateHead c={c} />
          {e?.low && e.high && pos && <span className={`lg-pos pos-${pos}`}><i aria-hidden="true" />{POS_WORDS[pos]}</span>}</div>}
        <span className="muted lc-small lc-listed" title={c.date ? `Listed ${shortDate(c.date)}` : undefined}>{c.date ? `Listed ${listedAgo(daysSince(c.date))}` : 'List date not given'}</span>
      </div>
      <div className="g-act">
        {more && <button type="button" className="lg-act-btn lg-sum-btn" aria-expanded={open} aria-controls={moreId} onClick={() => setOpen(!open)}>
          {`${open ? 'Hide' : 'Show'} ${c.summary ? 'summary' : 'details'}`}</button>}
        <button type="button" className="lg-act-btn" onClick={() => onOpen(c.id)}>Detailed view</button>
        <RowMenu c={c} hidden={isHidden} onHide={() => toggleHide(c.id)} />
      </div>
    </div>
    {more && <div className="lg-more" id={moreId} hidden={!open}>
      {c.summary ? <div className="lc-summary"><span className="lc-summary-k">Listing summary</span><p>{c.summary}</p></div>
        : <SummaryReason r={summaryReason(c.summaryNone)} />}
      {photoCity && <div className={`lc-summary ${c.photo && clearCount(c.photo) ? '' : 'none'}`}><span className="lc-summary-k">Photo findings</span>
        {c.photo ? <Photos c={c} /> : <ReasonLine r={photoReason(c.photoNone)} />}</div>}
      {e?.kind === 'condo' && <p className="muted lc-small">{CONDO_BASIS}</p>}
    </div>}
  </article>
}

function SummaryReason({ r }: { r: Reason }) {
  return <div className={`lc-summary${r.result ? '' : ' none'}`}><span className="lc-summary-k">Listing summary</span>
    <ReasonLine r={r} /></div>
}

function Photos({ c }: { c: Card }) {
  const p = c.photo!
  const href = safeUrl(p.creditUrl ?? c.url)
  // the row counts and shows clear findings only; low-confidence ones are in the panel, on request
  const n = clearCount(p)
  const crops = clearCrops(p.crops)
  return <div className="lc-photos">
    <span className={`lc-small ${n ? '' : 'muted'}`} title={PHOTO_METHOD}>{n ? seenCount(n) : NONE_SEEN}</span>
    {hasClearInconsistency(p) && <OddMark tip={ODD_CARD} />}
    {crops.length > 0 && <span className="lc-crops">
      {crops.slice(0, 5).map((x) => <a key={x.src} href={href} target="_blank" rel="noopener noreferrer" title={`${x.label}. Opens the listing.`}>
        <CropImage src={x.src} alt={`${x.label}, seen in a listing photo`} mark={x.mark} point={x.point} cover /></a>)}
      {crops.length > 5 && <a className="lc-more" href={href} target="_blank" rel="noopener noreferrer" title="More crops. Opens the listing.">+{crops.length - 5}</a>}
    </span>}
  </div>
}

// ---- the estimate and its breakdown (an instant popover on hover, focus or tap) ----
function EstimateHead({ c }: { c: Card }) {
  const e = modelEstimate(c)
  if (!e) return <InfoTip tip={c.noEstimate} label={c.noEstimate ? `No estimate: ${c.noEstimate}` : undefined}><span className="lc-score none"><b>No estimate</b></span></InfoTip>
  return <InfoTip tip={<Breakdown c={c} e={e} />} tipClass="lc-est-tip" label={estimateLabel(e)}><EstChip e={e} price={c.price!} /></InfoTip>
}
