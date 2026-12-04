"""Which listings belong to the two Bay Area places, by county ZIP codes and towns rather than one town name.

San Francisco is one city and one county: every 941xx code except 94128 (the airport, in San Mateo County).
Alameda County: the county's ZIP codes, and one of its towns, because a few codes cross the county line (94707 and
94708 are Berkeley in Alameda County and Kensington in Contra Costa County).
"""
import re

SF_ZIP = re.compile(r"^941\d\d$")
SF_NOT = {"94128"}
ALAMEDA_ZIPS = {
    "94501", "94502", "94536", "94537", "94538", "94539", "94540", "94541", "94542", "94543", "94544", "94545",
    "94546", "94550", "94551", "94552", "94555", "94557", "94560", "94566", "94568", "94577", "94578", "94579",
    "94580", "94586", "94587", "94588", "94601", "94602", "94603", "94604", "94605", "94606", "94607", "94608",
    "94609", "94610", "94611", "94612", "94613", "94614", "94615", "94617", "94618", "94619", "94620", "94621",
    "94702", "94703", "94704", "94705", "94706", "94707", "94708", "94709", "94710", "94712", "94720",
}
ALAMEDA_TOWNS = {
    "alameda", "albany", "ashland", "berkeley", "castro valley", "cherryland", "dublin", "emeryville", "fairview",
    "fremont", "hayward", "livermore", "newark", "oakland", "piedmont", "pleasanton", "san leandro", "san lorenzo",
    "sunol", "union city",
}


def in_place(city, zip_code, town=None, state="CA"):
    """True when a listing at this ZIP code (and town, where the place needs one) lies in the place."""
    zip_code = str(zip_code or "").strip()[:5]
    if str(state or "").strip().upper() not in ("CA", "CALIFORNIA"):
        return False
    if city == "san-francisco":
        return bool(SF_ZIP.match(zip_code)) and zip_code not in SF_NOT
    if city == "alameda":
        return zip_code in ALAMEDA_ZIPS and str(town or "").strip().lower() in ALAMEDA_TOWNS
    return False


def address_parts(address):
    """(town, state, ZIP) from "1257 Dolores St a,  San Francisco, CA 94110", or Nones."""
    match = re.search(r",\s*([^,]+?),\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?\s*$", address or "")
    return (match[1].strip(), match[2], match[3]) if match else (None, None, None)
