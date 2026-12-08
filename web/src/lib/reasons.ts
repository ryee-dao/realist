// Why a listing card has no summary or no photo findings, from the codes the engine writes on the card
// (engine/listing_cards.py SUMMARY_NONE: `summaryNone`; engine/listing_analysis.py PHOTO_NONE: `photoNone`).
// `pending` reasons are filled by a later run and read as "not run yet"; every other reason is permanent for the
// listing as it is now, so the card says why. A tip is given only where one more sentence adds something.
// Card files written before these fields (or an unknown code) fall back to the texts the cards always showed.

// `result`: what the reader found, shown in the normal summary style (not the muted "none" style): it is a result,
// not a gap.
export type Reason = { text: string; tip?: string; pending: boolean; result?: boolean }

const SUMMARY: Record<string, Omit<Reason, 'pending'>> = {
  none: { text: 'No listing description', tip: 'We have no description text for this listing.' },
  short: { text: 'No summary: description too short' },
  // read with the current reader, text unchanged, no fact kept: a neutral statement of what the reader did
  empty: { text: 'The AI reader found no facts in the listing description beyond those on this card.',
    tip: 'The reader keeps only facts about this home or sale that are not already on the card.', result: true },
  // facts kept (they are in the listing's details), but no summary passed the checks, the second pass's included
  checks: { text: 'Not summarised yet' },
  old: { text: 'No summary after 30 days', tip: 'Summaries are shown for 30 days from the list date.' },
  removed: { text: 'No summary: removed on request' },
}

const PHOTO: Record<string, Omit<Reason, 'pending'>> = {
  none: { text: 'No photos to read' },
  few: { text: 'Too few photos to read', tip: 'Photos are read when a listing gives us at least 3. This one gave fewer.' },
  old: { text: 'No photo findings after 30 days', tip: 'Photo findings are kept for 30 days from the list date.' },
  robots: { text: "Photos can't be read: site rules unclear",
    tip: "The site that holds these photos doesn't serve access rules we can read, so we leave them alone. We check again each week." },
}

/** The card's line under "Listing summary" when there is no summary. */
export function summaryReason(code?: string | null): Reason {
  if (code === 'pending') return { text: 'Not summarised yet', pending: true }
  const r = code ? SUMMARY[code] : undefined
  return r ? { ...r, pending: false } : { text: 'No summary', pending: true }
}

/** The card's line under "Photo findings" (and the panel's Photos tab) when there are no photo findings. */
export function photoReason(code?: string | null): Reason {
  const r = code ? PHOTO[code] : undefined
  return r ? { ...r, pending: false } : { text: 'Photo analysis not run yet', pending: true }
}
