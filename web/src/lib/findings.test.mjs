// Run with: node src/lib/findings.test.mjs   (Node 22.18+ strips the TypeScript types in findings.ts)
import assert from 'node:assert/strict'
import { clearCount, clearCrops, lessClearCount, shownFindings } from './findings.ts'

// 1. the headline count is the clear findings' count
assert.equal(clearCount({ findings: 5, clearFindings: 2, allLow: false }), 2)
assert.equal(clearCount({ findings: 3, clearFindings: 0, allLow: true }), 0)
assert.equal(clearCount(undefined), 0)
assert.equal(clearCount(null), 0)
// older files without clearFindings: all low confidence reads as none; otherwise every finding
assert.equal(clearCount({ findings: 3, allLow: true }), 0)
assert.equal(clearCount({ findings: 3, allLow: false }), 3)
assert.equal(clearCount({ findings: 0 }), 0)

// 2. the toggle: off lists clear findings only, on lists every one, in the same order
const fs = [{ id: 'a', lowConfidence: false, rooms: 1 }, { id: 'b', lowConfidence: true, rooms: 2 }, { id: 'c', rooms: 1 },
  { id: 'd', lowConfidence: true }]
assert.deepEqual(shownFindings(fs, false).map((f) => f.id), ['a', 'c'])
assert.deepEqual(shownFindings(fs, true).map((f) => f.id), ['a', 'b', 'c', 'd'])
assert.equal(lessClearCount(fs), 3)              // counted per room, as the headline is
assert.equal(lessClearCount([{ lowConfidence: false }]), 0)
// a listing whose findings are all low confidence: nothing listed until asked, the toggle holds them all
const allLow = [{ lowConfidence: true, rooms: 1 }, { lowConfidence: true, rooms: 1 }]
assert.deepEqual(shownFindings(allLow, false), [])
assert.equal(lessClearCount(allLow), 2)

// 3. the card's crops: a low-confidence crop is never handed to an image
assert.deepEqual(clearCrops([{ src: 'x', low: false }, { src: 'y', low: true }, { src: 'z' }]).map((c) => c.src), ['x', 'z'])



// 4. photo inconsistencies: findings like any other, and words that only point at what was seen
const { ODD_HEAD, ODD_MSG, ODD_CARD, hasClearInconsistency } = await import('./findings.ts')
const odd = [{ text: 'Sofa casts no shadow on floor', confidence: 0.8, lowConfidence: false },
  { text: 'Same room shown empty and furnished', confidence: 0.5, lowConfidence: true }]
assert.deepEqual(shownFindings(odd, false).map((f) => f.text), ['Sofa casts no shadow on floor'])
assert.equal(lessClearCount([...allLow, ...odd]), 3)
assert.equal(ODD_MSG, 'Visual inconsistency in a photo')
assert.equal(ODD_CARD, 'A photo has a visual inconsistency')
assert.equal(ODD_HEAD, 'Photo inconsistencies')
const conclusion = /edit|stag|virtual|alter|generat|render|retouch|fake|artificial|digital|manipulat|composit|\bai\b|possibl|suspect/i
for (const s of [ODD_HEAD, ODD_MSG, ODD_CARD]) assert.doesNotMatch(s, conclusion)
assert.equal(hasClearInconsistency({ inconsistencies: 1 }), true)
assert.equal(hasClearInconsistency({}), false)          // a card file built before them
assert.equal(hasClearInconsistency(undefined), false)
// counted: a card whose only clear finding is an inconsistency reads "1 finding" (the engine's clearFindings has it);
// one whose only inconsistency is low confidence reads none
assert.equal(clearCount({ findings: 1, clearFindings: 1, allLow: false, inconsistencies: 1 }), 1)
assert.equal(clearCount({ findings: 1, clearFindings: 0, allLow: true, inconsistencies: 0 }), 0)

// 5. crop pairs: two crops a difference, captioned Photo A / Photo B; a low-confidence pair is not even listed (so its
// crops are never requested) until the toggle is on; the group heading carries its own count
const { oddHead, pairCrops } = await import('./findings.ts')
const pairs = [
  { text: 'Room is empty in one photo and furnished in the other', confidence: 0.8, lowConfidence: false,
    crops: [{ src: 'a.jpg', caption: 'Photo A', share: 0.1 }, { src: 'b.jpg', caption: 'Photo B', share: 0.1 }] },
  { text: 'Ceiling stain in one photo, not in the other', confidence: 0.4, lowConfidence: true,
    crops: [{ src: 'c.jpg', caption: 'Photo A' }, { src: 'd.jpg', caption: 'Photo B' }] },
  { text: 'Window is boarded in one photo and glazed in the other', confidence: 0.7, lowConfidence: false },
]
assert.deepEqual(pairCrops(shownFindings(pairs, false)).map((x) => x.crop.src), ['a.jpg', 'b.jpg'])
assert.deepEqual(pairCrops(shownFindings(pairs, true)).map((x) => x.crop.src), ['a.jpg', 'b.jpg', 'c.jpg', 'd.jpg'])
assert.deepEqual(pairCrops(shownFindings(pairs, true)).map((x) => x.crop.caption), ['Photo A', 'Photo B', 'Photo A', 'Photo B'])
assert.equal(oddHead(2), 'Photo inconsistencies (2)')
// never a line without its images: unpaired items (files built before the rule) are not listed or counted by the toggle
const { pairedOnly } = await import('./findings.ts')
assert.deepEqual(pairedOnly(pairs).map((p) => p.text), [pairs[0].text, pairs[1].text])
assert.equal(lessClearCount(pairedOnly([{ text: 'Same room shown empty and furnished', confidence: 0.5, lowConfidence: true }])), 0)
for (const p of pairs) assert.doesNotMatch(p.text, conclusion)

// 6. the listing's own staging label reads as the listing's statement, for new card files and for those built before
const { isPhotoLabelNote, photoLabelNote, listingLabel, LABEL_NOTE_PREFIX } = await import('./findings.ts')
const oldNote = { text: 'Photos virtually staged (labelled)', kind: 'photo' }
const newNote = { text: 'Listing says: digitally altered', kind: 'photo' }
assert.equal(isPhotoLabelNote(oldNote), true)
assert.equal(isPhotoLabelNote(newNote), true)
assert.equal(isPhotoLabelNote({ text: 'Not shown in photos: kitchen', kind: 'photo' }), false)
assert.equal(isPhotoLabelNote({ text: 'Listing says: as-is', kind: 'text' }), false)   // a description tag, not this
assert.equal(photoLabelNote(oldNote.text), 'Listing says: virtually staged')
assert.equal(photoLabelNote(newNote.text), newNote.text)
assert.equal(listingLabel('Digitally Altered'), 'Listing label: “Digitally Altered”')
assert.ok(photoLabelNote(oldNote.text).startsWith(LABEL_NOTE_PREFIX))
console.log('findings tests passed')
