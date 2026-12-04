/** San Francisco publishes no sale prices: each one shown there is estimated from the tax roll (engine/sources/
 *  san_francisco.py, engine/cities.py price_note). One home's price carries a "≈" and EST_TIP (components/bits.tsx
 *  Est); the caution is said once in the page head and in Methods (components/RollNote.tsx). */
export const EST_TIP = 'Estimated from the tax roll, not a recorded sale price'
/** What a count is there: sales the roll shows, not every sale (coverage swings 10–15 points from year to year). */
export const ROLL_COUNT = 'Sales seen in tax records'
