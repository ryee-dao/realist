import { usd } from '../lib/format'
import { InfoTip } from './InfoTip'
import { Card, monthYear } from './listingParts'

// The "Last sold" line under the asking price, and the same facts in the panel's "This address" section.
// Three cases, from the card (engine/last_sales.py card_fields):
// - lastSale: the address's latest ordinary recorded sale: "Last sold $292,500 · Jun 2021" (nothing more to say);
// - lastTransfer: its latest recorded transfer is not an ordinary sale (a sheriff's sale...), named as the record names
//   it; the ordinary sale before it, if any, in the tip and as a second panel line;
// - lastSaleNone: why there is no last sale, a short muted badge with a one-sentence tip.
// A badge with a tip has dotted-underlined text and opens on hover, focus or tap (InfoTip). An older card file with
// none of these fields shows nothing.

type Text = { text: string; tip: string }

const NONE_SINCE: Record<string, Text> = {
  philadelphia: { text: 'none on record', tip: "The city's sale records show no sale of this address at a market price." },
  nyc: { text: 'none since 2003', tip: "The city's deed records from 2003 on show no sale of this address at a market price." },
  chicago: { text: 'none since 2000', tip: "The county's sale records from 2000 on show no sale of this address at a market price." },
  alameda: { text: 'none since 2024', tip: "The county's public list of recorded prices covers about the last two years, and it shows no sale of this address." },
  norfolk: { text: 'none since 2019', tip: "The city's sale records from 2019 on show no sale of this address at a market price." },
}

export function noneText(code: string, cityId: string): Text | null {
  const county = cityId === 'chicago' || cityId === 'alameda' ? "county's" : "city's"
  switch (code) {
    case 'none': return NONE_SINCE[cityId] ?? { text: 'none on record', tip: 'The sale records show no sale of this address at a market price.' }
    case 'address': return { text: 'address not matched', tip: `We could not match this address to a single home in the ${county} property records.` }
    case 'unit': return { text: 'unit not matched', tip: "The records list this building by unit, and the listing's unit could not be matched." }
    case 'coop': return { text: 'co-op, none since 2016', tip: "Co-op sales are only in the city's files from 2016, and they show no sale of this apartment." }
    case 'price': return cityId === 'san-francisco'
      ? { text: 'no public price', tip: 'San Francisco does not publish recorded sale prices.' }
      : { text: 'no public price', tip: `The ${county} public list has no recorded price for this address's sales.` }
    case 'records': return { text: 'records unclear', tip: `The ${county} records disagree about this home's latest sale, so no price is shown.` }
    case 'unchecked': return { text: 'not checked yet', tip: `The ${county} sale records have not been checked for this address yet.` }
    default: return null
  }
}

type Transfer = NonNullable<Card['lastTransfer']>

export function transferText(t: Transfer, cityId = ''): Text & { label: string; value: string } {
  const county = cityId === 'chicago' || cityId === 'alameda' ? 'county' : 'city'
  const when = monthYear(t.date)
  const before = t.before ? ` Before that: sold ${usd(t.before.price)} · ${monthYear(t.before.date)}.` : ''
  const priced = `${t.price ? `${usd(t.price)} · ` : ''}${when}`
  const out = (label: string, value: string, tip: string) => ({ label, value, text: `${label} ${value.replace(/^· /, '')}`.replace(`${label} ${when}`, `${label} · ${when}`), tip })
  switch (t.kind) {
    case 'sheriff': return out("Sheriff's sale", priced, `The latest recorded transfer is a sheriff's deed.${before}`)
    case 'multi': return out('Multi-property sale', priced,
      `The latest recorded sale covered several properties; its price is for all of them, not this home alone.${before}`)
    case 'quitclaim': return out('Quit-claim transfer', when, `The latest recorded transfer is a quit-claim deed, not an ordinary sale.${before}`)
    case 'executor': return out("Executor's deed", when, `The latest recorded transfer is an executor's deed, not an ordinary sale.${before}`)
    case 'partial': return out('Partial-interest deed', when,
      `The latest recorded deed transferred part of the property or some of its rights, not the whole home.${before}`)
    case 'nonhome': return out('Non-home parcel sale', when,
      `The ${county} recorded this sale for a property type that is not a home, so its price is not shown.${before}`)
    default: return out('Non-market transfer', when, `The latest recorded transfer was not an ordinary sale, so no price is shown.${before}`)
  }
}

/** The line under the asking price: a small caps label and its value, or null. A value with a tip is dotted-underlined. */
export function LastSoldBadge({ c, cityId }: { c: Card; cityId: string }) {
  if (c.lastSale) return <span className="lc-sold"><span className="lc-sold-k">Last sold</span><b className="lc-sold-v">{usd(c.lastSale.price)}</b> <span className="lc-sold-d">· {monthYear(c.lastSale.date)}</span></span>
  if (c.lastTransfer) {
    const t = transferText(c.lastTransfer, cityId)
    return <span className="lc-sold is-transfer"><span className="lc-sold-k">{t.label}</span>
      <InfoTip tip={t.tip} className="lc-sold-why" label={`${t.text}. ${t.tip}`}>{t.value}</InfoTip></span>
  }
  const n = c.lastSaleNone ? noneText(c.lastSaleNone, cityId) : null
  if (!n) return null
  return <span className="lc-sold is-quiet"><span className="lc-sold-k">Last sold</span>
    <InfoTip tip={n.tip} className="lc-sold-why" label={`Last sold: ${n.text}. ${n.tip}`}>{n.text}</InfoTip></span>
}

/** The panel's lines for "This address", or null. */
export function LastSoldLines({ c, cityId }: { c: Card; cityId: string }) {
  if (c.lastSale) return <p className="lc-small">Last sold <b>{usd(c.lastSale.price)}</b> · {monthYear(c.lastSale.date)}</p>
  if (c.lastTransfer) {
    const t = c.lastTransfer
    return <>
      <p className="lc-small">{transferText(t, cityId).text}</p>
      <p className="lc-small muted">{transferText({ ...t, before: undefined }, cityId).tip}</p>
      {t.before && <p className="lc-small">Before that: sold <b>{usd(t.before.price)}</b> · {monthYear(t.before.date)}</p>}
    </>
  }
  const n = c.lastSaleNone ? noneText(c.lastSaleNone, cityId) : null
  return n && <>
    <p className="lc-small">Last sold: {n.text}</p>
    <p className="lc-small muted">{n.tip}</p>
  </>
}
