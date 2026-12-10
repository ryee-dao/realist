"""Which listings belong to Norfolk, Virginia, by ZIP code and town together.

Norfolk is an independent city (its own county). Its ZIP codes are 235xx, but two of them reach over the city line
(23502 and 23518 into Virginia Beach), and the brokerage searches that list Norfolk homes are regional, so a home in
Virginia Beach, Chesapeake or Portsmouth can sit on the same page. A listing is Norfolk's only when its ZIP code is one
of NORFOLK_ZIPS and its town is Norfolk.

NORFOLK_ZIPS: the USPS codes whose place name is Norfolk, VA: the residential ones (23502-23511, 23513, 23517, 23518,
23523), the university's (23529) and post-office-box and single-address codes (23501, 23506, 23514, 23515, 23519,
23541, 23551). 23521 (the Little Creek base, in Virginia Beach) is left out.
"""
import re

NORFOLK_ZIPS = {
    "23501", "23502", "23503", "23504", "23505", "23506", "23507", "23508", "23509", "23510", "23511", "23513",
    "23514", "23515", "23517", "23518", "23519", "23523", "23529", "23541", "23551",
}
TOWNS = {"norfolk": {"norfolk"}}


def in_place(city, zip_code, town=None, state="VA"):
    """True when a listing at this ZIP code and town lies in the place."""
    zip_code = str(zip_code or "").strip()[:5]
    if str(state or "").strip().upper() not in ("VA", "VIRGINIA"):
        return False
    if city == "norfolk":
        return zip_code in NORFOLK_ZIPS and str(town or "").strip().lower() in TOWNS["norfolk"]
    return False


def address_parts(text):
    """(town, state, ZIP) from "Norfolk, VA 23508" or "627 W 29th St, Norfolk, VA 23508", or Nones."""
    match = re.search(r"(?:^|,)\s*([^,]+?),\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?\s*$", text or "")
    return (match[1].strip(), match[2], match[3]) if match else (None, None, None)
