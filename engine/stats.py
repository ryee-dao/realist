"""Small, pure statistical helpers used by the analytics build. Standard library only."""
import functools
import math
import random

EXACT_LIMIT = 1000   # above this many events or sales, normal approximations are accurate and much cheaper


def _binom_cdf_half(k, n):
    """P(X <= k) for X ~ Binomial(n, 0.5), exact."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    return sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n


def poisson_two_count_p(a, b):
    """Two-sided p-value for H0: two Poisson counts a and b share one rate (equal exposure).

    Conditional on the total n = a + b, a is Binomial(n, 0.5) under H0. Exact for small totals,
    normal approximation with continuity correction for large ones.
    """
    n = a + b
    if n == 0:
        return 1.0
    k = min(a, b)
    if n <= EXACT_LIMIT:
        return min(1.0, 2 * _binom_cdf_half(k, n))
    z = (abs(a - n / 2) - 0.5) / math.sqrt(n / 4)
    return min(1.0, math.erfc(max(0.0, z) / math.sqrt(2)))


def count_trend(cur, prev, min_total=20, alpha=0.05):
    """('up' | 'down' | 'flat', percent change or None). A change is published only when it is
    unlikely to be chance: enough events and p < alpha on the two-count test."""
    total = cur + prev
    if total < min_total or prev == 0 or poisson_two_count_p(cur, prev) >= alpha:
        return "flat", None
    change = round((cur / prev - 1) * 100, 1)
    return ("up" if cur > prev else "down"), change


Z_USUAL = 1.959963984540054   # a change beyond this many "usual swings" is shown (about 1 area in 20 with no real change)


def city_change(pairs, min_each=10):
    """The city's log change over the areas a change can be shown for: ln(sum cur / sum prev) over (cur, prev) pairs
    with min_each+ on both sides, or None if there are none. swing_trend takes it out of each area's change."""
    ok = [(c, p) for c, p in pairs if c >= min_each and p >= min_each]
    if not ok:
        return None
    return math.log(sum(c for c, _ in ok) / sum(p for _, p in ok))


def swing_trend(cur, prev, swing, min_each=10, city=None):
    """('up' | 'down' | 'flat', percent change or None) for an area's count against the year before.

    Did this area move differently from its city? Its log change beyond the city's own (`city`, from city_change;
    None takes nothing out) varies by chance, 1/cur + 1/prev (Poisson), plus `swing`^2: the usual extra year-to-year
    swing (log points) that areas of every size show in that city (reclassifications, one building's calls, shifting
    patrols). It is measured once per city, robustly (median-based), on earlier year pairs only (see
    tools/incident_swing.py), and fixed, never tuned on the latest year. Shown only when
    |ln(cur / prev) - city| > Z_USUAL * sqrt(1/cur + 1/prev + swing^2). The direction and percent returned are the
    area's own raw change (the site shows the city's change beside it); no change of its own (cur == prev) is flat.
    """
    if swing is None or cur < min_each or prev < min_each:
        return "flat", None
    z = abs(math.log(cur / prev) - (city or 0.0)) / math.sqrt(1 / cur + 1 / prev + swing * swing)
    if z <= Z_USUAL or cur == prev:
        return "flat", None
    return ("up" if cur > prev else "down"), round((cur / prev - 1) * 100, 1)


def raw_change(cur, prev, min_each=10):
    """The count's change on the year before in %, one decimal, whatever swing_trend judges of it; None below the same
    floor of `min_each` on either side (too few to tell). swing_trend's flag says whether it is beyond the usual swing."""
    if cur < min_each or prev < min_each:
        return None
    return round((cur / prev - 1) * 100, 1)


def eb_rates(counts, pops):
    """Global empirical-Bayes rates (Marshall 1991): each area's raw rate is pulled toward the
    overall rate, more strongly the smaller its population.

    Returns (shrunk rates per person, overall rate m, between-area variance s2, weights).
    """
    pairs = [(o, p) for o, p in zip(counts, pops) if p > 0]
    if not pairs:
        return [None] * len(counts), None, None, [None] * len(counts)
    total_o = sum(o for o, _ in pairs)
    total_p = sum(p for _, p in pairs)
    m = total_o / total_p
    p_bar = total_p / len(pairs)
    s2 = sum(p * (o / p - m) ** 2 for o, p in pairs) / total_p - m / p_bar
    s2 = max(0.0, s2)
    out, weights = [], []
    for o, p in zip(counts, pops):
        if p <= 0:
            out.append(None)
            weights.append(None)
            continue
        w = s2 / (s2 + m / p) if s2 + m / p > 0 else 0.0
        out.append(w * (o / p) + (1 - w) * m)
        weights.append(w)
    return out, m, s2, weights


@functools.lru_cache(maxsize=4096)   # a pure function of n: the build and audits ask for the same n many times
def median_ci_ranks(n, conf=0.95):
    """1-based ranks (l, u) so that [x_(l), x_(u)] covers the population median with probability
    >= conf, distribution-free. None when n is too small for any such interval (n < 6 at 95%)."""
    if n < 1:
        return None
    if n <= EXACT_LIMIT:
        best = None
        tail = 0.0
        for l in range(1, n // 2 + 1):
            tail += math.comb(n, l - 1) / 2 ** n       # P(X <= l - 1)
            if 1 - 2 * tail >= conf:
                best = l
            else:
                break
        return (best, n + 1 - best) if best else None
    z = 1.959963984540054 if conf == 0.95 else _z(conf)
    l = int(math.floor((n - z * math.sqrt(n)) / 2))
    return max(1, l), min(n, n + 1 - max(1, l))


def _z(conf):
    lo, hi = 0.0, 10.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if math.erf(mid / math.sqrt(2)) < conf:
            lo = mid
        else:
            hi = mid
    return hi


def median_ci(sorted_values, conf=0.95):
    """(low, high) distribution-free interval for the median of already sorted values, or (None, None)."""
    ranks = median_ci_ranks(len(sorted_values), conf)
    if not ranks:
        return None, None
    return sorted_values[ranks[0] - 1], sorted_values[ranks[1] - 1]


def median_change_se(before_sorted, now_sorted, conf=0.95):
    """(log change, its standard error) from one sample's median to another's, or None.

    Each median's distribution-free interval (median_ci) is turned into a spread on the log scale (interval width over
    2 z) and the two are added as independent. Where the interval's ranks cover more than `conf` (small samples),
    the spread errs wide. None when either sample is too small for an interval (under 6 at 95%) or a bound is not
    positive."""
    lo1, hi1 = median_ci(before_sorted, conf)
    lo2, hi2 = median_ci(now_sorted, conf)
    if None in (lo1, hi1, lo2, hi2) or min(lo1, lo2) <= 0:
        return None
    n1, n2 = len(before_sorted), len(now_sorted)
    m1 = (before_sorted[(n1 - 1) // 2] + before_sorted[n1 // 2]) / 2
    m2 = (now_sorted[(n2 - 1) // 2] + now_sorted[n2 // 2]) / 2
    z = 1.959963984540054 if conf == 0.95 else _z(conf)
    se = math.hypot((math.log(hi1) - math.log(lo1)) / (2 * z), (math.log(hi2) - math.log(lo2)) / (2 * z))
    return math.log(m2 / m1), se


def _quantile(sorted_values, q):
    pos = (len(sorted_values) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def log_median_se(sorted_values):
    """Standard error of the log of a sample's median: sqrt(pi/2) x sd / sqrt(n), the sd of the log prices taken
    robustly as IQR / 1.349. Smooth in n (unlike the rank interval of median_ci, whose two order statistics make a
    noisy noise figure in small samples). Checked against a bootstrap in the 2026-11-28 review (median ratio
    0.98-1.03). None under 2 values or a non-positive value."""
    n = len(sorted_values)
    if n < 2 or sorted_values[0] <= 0:
        return None
    logs = [math.log(v) for v in sorted_values]
    return math.sqrt(math.pi / 2) * (_quantile(logs, 0.75) - _quantile(logs, 0.25)) / 1.349 / math.sqrt(n)


BOOT_DRAWS = 1000        # bootstrap draws behind boot_log_median_se (Monte Carlo error of the noise figure about 2%)
BOOT_SEED = 20261130


@functools.lru_cache(maxsize=8192)
def _boot_median_ranks(n, draws=BOOT_DRAWS, seed=BOOT_SEED):
    """`draws` index pairs (i, j) into a sorted sample of size n: where the median of a resample of n with replacement
    falls (the average of positions i and j; i == j for odd n). The k-th smallest of n uniform draws is Beta(k, n-k+1)
    and the next one lies a Beta(1, n-k) share of the rest above it; a draw's position is floor(n x uniform). Exact in
    distribution for resampling with replacement, and it depends on n only: seeded by n, cached, the same every build."""
    rnd = random.Random(f"{seed}:{n}")
    k = (n + 1) // 2
    out = []
    for _ in range(draws):
        u = rnd.betavariate(k, n - k + 1)
        i = min(n - 1, int(n * u))
        if n % 2:
            out.append((i, i))
        else:
            v = u + (1 - u) * rnd.betavariate(1, n - k)
            out.append((i, min(n - 1, int(n * v))))
    return tuple(out)


def boot_log_median_se(sorted_values, draws=BOOT_DRAWS, seed=BOOT_SEED):
    """Standard error of the log of a sample's median, from a seeded bootstrap (no shape assumed for the prices).

    Replaces log_median_se for the growth figures (review 2026-11-30, analysis/growth-noise): that formula assumes the
    log prices are bell-shaped, and where an area's sales mix very different homes (most of all in New York) the
    median moves more than it says. None under 2 values or a non-positive value."""
    n = len(sorted_values)
    if n < 2 or sorted_values[0] <= 0:
        return None
    logs = [math.log((sorted_values[i] + sorted_values[j]) / 2) for i, j in _boot_median_ranks(n, draws, seed)]
    m = sum(logs) / len(logs)
    return math.sqrt(sum((x - m) ** 2 for x in logs) / (len(logs) - 1))


def change_range(log_change, se, conf):
    """(low, high), in %, of a central `conf` range around a log change with standard error `se`."""
    z = 1.959963984540054 if conf == 0.95 else _z(conf)
    return round((math.exp(log_change - z * se) - 1) * 100, 1), round((math.exp(log_change + z * se) - 1) * 100, 1)


def median_change_range(before_sorted, now_sorted, conf=0.95):
    """(low, high) likely range, in %, of the change from one sample's median to another's, or (None, None).

    The range is put around the observed change from median_change_se. Approximate, but it says when a change in a
    median is smaller than what the luck of which homes sold could produce."""
    got = median_change_se(before_sorted, now_sorted, conf)
    if got is None:
        return None, None
    return change_range(got[0], got[1], conf)


SPREAD_FLOOR = 1e-4   # (log units)²: a real spread between areas is never taken as zero (a 1% sd; never binds in practice)


def shrink_weights(values, ses, floor=SPREAD_FLOOR):
    """(real spread², [weight per value]) for noisy figures of many areas (empirical Bayes, method of moments).

    The real spread between areas is the observed variance of the figures less their average noise variance (floored
    at `floor`); each figure's weight = real² / (real² + its noise²): the share of its distance from the middle that
    is likely real rather than the luck of which homes sold. No tuned constants. (None, [None, ...]) for fewer than two values."""
    n = len(values)
    if n < 2:
        return None, [None] * n
    mean = sum(values) / n
    observed = sum((v - mean) ** 2 for v in values) / n
    real = max(floor, observed - sum(s * s for s in ses) / n)
    return real, [real / (real + s * s) for s in ses]


HALF_SPLITS = 200       # random half-splits averaged by half_sample_spread (fixed seed: the same answer every build)
HALF_SEED = 20261130


def half_sample_spread(samples, splits=HALF_SPLITS, seed=HALF_SEED, floor=SPREAD_FLOOR):
    """Real spread² between areas of a change in median price, with no noise model (audit 2026-11-30, E): each area's
    sales in each window are split at random into two halves, and the change is worked out on each half; the halves'
    luck is independent, so across areas only the real part of the change is shared, and the covariance of the two
    half-changes estimates its variance. Averaged over `splits` seeded splits; floored at `floor`.
    `samples`: [(prices now, prices before)] per area, each window with at least 4 prices. None for fewer than two areas."""
    rows = [(sorted(a), sorted(b)) for a, b in samples if min(len(a), len(b)) >= 4]   # sorted: input order cannot matter
    if len(rows) < 2:
        return None
    rnd = random.Random(seed)

    def med(v):
        v = sorted(v)
        pos = (len(v) - 1) / 2
        return (v[math.floor(pos)] + v[math.ceil(pos)]) / 2

    covs = []
    for _ in range(splits):
        xs, ys = [], []
        for now, bef in rows:
            rnd.shuffle(now); rnd.shuffle(bef)
            hn, hb = len(now) // 2, len(bef) // 2
            xs.append(math.log(med(now[:hn]) / med(bef[:hb])))
            ys.append(math.log(med(now[hn:2 * hn]) / med(bef[hb:2 * hb])))
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        covs.append(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs))
    return max(floor, sum(covs) / len(covs))


def solve(a, b):
    """Solve a x = b by Gaussian elimination with partial pivoting. None if singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-9:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def repeat_sales_index(pairs, periods):
    """Bailey-Muth-Nourse repeat-sales index.

    pairs: (first_period, second_period, log(price2 / price1)) with periods 0..periods-1, oldest first.
    Regresses log price ratios on dummies (+1 at the second sale's period, -1 at the first's) by
    ordinary least squares, solved through the normal equations. The oldest period with any sales is
    the base (log index 0). Returns (index levels with base = 1.0, half-pairs per period); a level is
    None for periods with no sales or when the system cannot be solved.
    """
    half = [0] * periods
    for t1, t2, _ in pairs:
        half[t1] += 1
        half[t2] += 1
    used = [t for t in range(periods) if half[t]]
    if len(used) < 2:
        return [None] * periods, half
    base, free = used[0], used[1:]
    col = {t: i for i, t in enumerate(free)}
    k = len(free)
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for t1, t2, y in pairs:
        i, j = col.get(t2), col.get(t1)     # base period has no column
        if i is not None:
            xtx[i][i] += 1
            xty[i] += y
        if j is not None:
            xtx[j][j] += 1
            xty[j] -= y
        if i is not None and j is not None:
            xtx[i][j] -= 1
            xtx[j][i] -= 1
    beta = solve(xtx, xty)
    if beta is None:
        return [None] * periods, half
    levels = [None] * periods
    levels[base] = 1.0
    for t, i in col.items():
        levels[t] = math.exp(beta[i])
    return levels, half


# ---- a count floor for grades, from a city's own figures ---------------------------------------------------------

def norm_ppf(p):
    """Inverse standard normal (Acklam's rational approximation, |error| < 1.2e-9)."""
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    if p < 0.02425:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > 1 - 0.02425:
        return -norm_ppf(1 - p)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def chi2_ppf(p, df):
    """Wilson-Hilferty approximation to a chi-square quantile (good to a few % from df = 2)."""
    if df <= 0:
        return 0.0
    z = norm_ppf(p)
    k = 2 / (9 * df)
    return max(0.0, df * (1 - k + z * math.sqrt(k)) ** 3)


def poisson_range(k, conf=0.9):
    """Likely range of a Poisson mean given an observed count k (the chi-square form of Garwood's interval)."""
    a = (1 - conf) / 2
    lo = 0.0 if k == 0 else chi2_ppf(a, 2 * k) / 2
    return lo, chi2_ppf(1 - a, 2 * k + 2) / 2


FLOOR_STEPS = (20, 30, 40, 50, 75, 100, 150, 200, 300)   # the tidy values a count floor may take


def wide_share(counts, pops, floor):
    """Among areas with at least `floor` events: (share in % whose 90% chance range of the rate spans three or more
    grades, how many). Grades are fifths of the city's shrunk rates (eb_rates), as on the site."""
    est, _, _, _ = eb_rates(counts, pops)
    rates = sorted(e * 1000 for e in est if e is not None)
    if not rates:
        return None, 0

    def q(p):
        pos = p * (len(rates) - 1)
        lo, hi = math.floor(pos), math.ceil(pos)
        return rates[lo] + (rates[hi] - rates[lo]) * (pos - lo)
    cuts = [q(p) for p in (0.2, 0.4, 0.6, 0.8)]
    sel = [(c, p) for c, p in zip(counts, pops) if c >= floor and p > 0]
    wide = 0
    for c, p in sel:
        lo, hi = poisson_range(c)
        wide += sum(lo / p * 1000 < x < hi / p * 1000 for x in cuts) >= 2
    return (wide / len(sel) * 100 if sel else None), len(sel)


def grade_floor(counts, pops, steps=FLOOR_STEPS):
    """The smallest step at which no area at or above it has a 90% chance range spanning three or more grades (the
    rule pre-registered in analysis/property-v2: as with violent incidents at 50). None when no step meets it."""
    for f in steps:
        share, n = wide_share(counts, pops, f)
        if share is not None and share == 0:
            return f
    return None
