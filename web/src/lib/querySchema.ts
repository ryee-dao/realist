/** Column types of the Explore tables, in step with QUERY_TYPES and AREA_COLUMNS in engine/analytics.py.
 *  Kept apart from lib/duck.ts so the page can list them before DuckDB has loaded. */
export const SALES_TYPES: Record<string, string> = {
  date: 'DATE', price: 'INTEGER', type: 'VARCHAR', address: 'VARCHAR', zip: 'VARCHAR', area: 'VARCHAR', sqft: 'INTEGER',
  year_built: 'INTEGER', beds: 'INTEGER', lat: 'DOUBLE', lon: 'DOUBLE', assessed: 'BIGINT', parcel: 'VARCHAR', price_source: 'VARCHAR',
}
export const AREA_TYPES: Record<string, string> = {
  area: 'VARCHAR', area_group: 'VARCHAR', sales_12m: 'INTEGER', median_12m: 'INTEGER', median_12m_low: 'INTEGER',
  median_12m_high: 'INTEGER', median_yoy_pct: 'DOUBLE', median_yoy_low: 'DOUBLE', median_yoy_high: 'DOUBLE', ppsf_12m: 'INTEGER',
  median_5y_pct: 'DOUBLE', same_home_1y_pct: 'DOUBLE', same_home_5y_pct: 'DOUBLE', top_type: 'VARCHAR', rent: 'INTEGER',
  rent_asking: 'INTEGER', rent_paid_survey: 'INTEGER', rent_paid_today: 'INTEGER', gross_yield_pct: 'DOUBLE', under_50k_pct: 'INTEGER',
  lat: 'DOUBLE', lon: 'DOUBLE',
}
