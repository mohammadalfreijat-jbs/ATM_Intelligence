"""GeoATM API + static host.   Run:  .venv/Scripts/python.exe app/server.py   ->  http://localhost:8000"""
import calendar
import sys
import threading
from functools import lru_cache
from pathlib import Path

import duckdb
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "banking_dwh.duckdb"
DIST = ROOT / "app" / "web" / "dist"
OWN = "JBSBank"

_con = duckdb.connect(str(DB), read_only=True)
_con.execute("SET threads=4; SET memory_limit='1GB'")
_lock = threading.Lock()

app = FastAPI(title="JBSBank GeoATM")
app.add_middleware(GZipMiddleware, minimum_size=1000)


def rows(sql, params=()):
    with _lock:
        cur = _con.cursor()
    res = cur.execute(sql, params)
    cols = [d[0] for d in res.description]
    return [dict(zip(cols, r)) for r in res.fetchall()]


def ym_bounds(frm: int, to: int):
    if not (200001 <= frm <= to <= 203012):
        raise HTTPException(400, "from/to must be YYYYMM with from <= to")
    return frm * 100 + 1, to * 100 + 31


def prev_range(frm: int, to: int):
    n = (to // 100 - frm // 100) * 12 + (to % 100 - frm % 100) + 1
    def shift(ym, k):
        y, m = divmod(ym // 100 * 12 + ym % 100 - 1 - k, 12)
        return y * 100 + m + 1
    return shift(frm, n), shift(to, n)


R = dict(frm=Query(202511, alias="from"), to=Query(202610))


# ------------------------------------------------------------------ static network data
@app.get("/api/meta")
@lru_cache
def meta():
    banks = rows("""WITH m AS (SELECT bank_name, count(*) AS atms, count(*) FILTER (WHERE data_source <> 'Synthetic') AS real_atms
                               FROM dim_atm WHERE country = 'Jordan' GROUP BY 1)
                    SELECT b.bank_name AS bank, coalesce(m.atms, 0) AS atms, coalesce(m.real_atms, 0) AS real_atms, b.is_own_bank AS own,
                           b.official_atm_count AS official, b.official_atms_in_branches AS official_in_branch, b.status, b.merged_into
                    FROM dim_bank b LEFT JOIN m USING (bank_name)
                    WHERE coalesce(b.official_atm_count, 0) > 0 OR coalesce(m.atms, 0) > 0
                    ORDER BY b.is_own_bank DESC, (b.merged_into IS NOT NULL), b.official_atm_count DESC""")
    official = rows("""SELECT sum(official_atm_count)::INT AS official_total, sum(official_atms_in_branches)::INT AS official_in_branches,
                              any_value(official_as_of)::VARCHAR AS as_of, any_value(official_source) AS source
                       FROM dim_bank WHERE NOT is_own_bank""")[0]
    src = rows("SELECT data_source AS source, count(*) AS atms FROM dim_atm WHERE country='Jordan' GROUP BY 1 ORDER BY 2 DESC")
    cust = rows("""SELECT count(*) AS customers, count(*) FILTER (WHERE customer_status='Active') AS active FROM dim_customer""")[0]
    return {"own_bank": OWN, "min_ym": 202211, "max_ym": 202610, "banks": banks, "sources": src, "official": official, **cust}


@app.get("/api/official_by_gov")
@lru_cache
def official_by_gov():
    return rows("""WITH o AS (SELECT governorate, sum(official_atms)::INT AS official FROM ref_bank_atm_governorate GROUP BY 1),
                        m AS (SELECT governorate, count(*)::INT AS mapped FROM dim_atm
                              WHERE country = 'Jordan' AND NOT is_own_bank GROUP BY 1)
                   SELECT o.governorate, o.official, coalesce(m.mapped, 0) AS mapped FROM o LEFT JOIN m USING (governorate)
                   ORDER BY o.official DESC""")


@app.get("/api/atms")
@lru_cache
def atms():
    return rows("""SELECT atm_key AS k, bank_name AS b, is_own_bank AS o, round(latitude, 5) AS lat, round(longitude, 5) AS lon,
                   location_type AS t, location_name AS n, city AS c, district AS d, status AS s, data_source AS src,
                   is_cash_deposit_enabled AS dep
                   FROM dim_atm WHERE country = 'Jordan' ORDER BY is_own_bank, atm_key""")


@app.get("/api/branches")
@lru_cache
def branches():
    return rows("""SELECT branch_key AS k, branch_name AS n, branch_type AS t, city AS c, district AS d,
                   latitude AS lat, longitude AS lon FROM dim_branch""")


# ------------------------------------------------------------------ range-driven analytics
@app.get("/api/atm_usage")
def atm_usage(frm: int = R["frm"], to: int = R["to"]):
    return _atm_usage(frm, to)


@lru_cache(maxsize=64)
def _atm_usage(frm, to):
    a, b = ym_bounds(frm, to)
    return rows("""SELECT atm_key AS k, sum(withdrawals)::INT AS w, round(sum(withdrawal_amount_jod)) AS amt,
                   round(sum(fee_income_jod), 1) AS fee FROM agg_atm_daily
                   WHERE date_key BETWEEN ? AND ? GROUP BY 1 HAVING sum(withdrawals) > 0""", (a, b))


@app.get("/api/kpis")
def kpis(frm: int = R["frm"], to: int = R["to"]):
    return _kpis(frm, to)


@lru_cache(maxsize=64)
def _kpis(frm, to):
    def one(f, t):
        a, b = ym_bounds(f, t)
        r = rows("""SELECT sum(d.withdrawals) AS withdrawals, sum(d.withdrawal_amount_jod) AS amount_jod,
                    sum(d.withdrawals) FILTER (WHERE a.is_own_bank) AS on_us,
                    sum(d.withdrawals) FILTER (WHERE NOT a.is_own_bank AND a.country = 'Jordan') AS off_us,
                    sum(d.withdrawals) FILTER (WHERE a.country <> 'Jordan') AS abroad,
                    sum(d.fee_income_jod) FILTER (WHERE NOT a.is_own_bank AND a.country = 'Jordan') AS off_us_fees_jod,
                    count(DISTINCT d.atm_key) FILTER (WHERE NOT a.is_own_bank AND a.country = 'Jordan') AS competitor_atms_used
                    FROM agg_atm_daily d JOIN dim_atm a USING (atm_key) WHERE d.date_key BETWEEN ? AND ?""", (a, b))[0]
        dom = (r["on_us"] or 0) + (r["off_us"] or 0)
        r["on_us_share"] = (r["on_us"] or 0) / dom if dom else None
        return r
    cur = one(frm, to)
    pf, pt = prev_range(frm, to)
    prev = one(pf, pt) if pf >= 202211 else None
    return {"current": cur, "previous": prev, "previous_range": [pf, pt]}


@app.get("/api/onus_trend")
@lru_cache
def onus_trend():
    return rows("""SELECT d.date_key // 100 AS ym,
                   sum(d.withdrawals) FILTER (WHERE a.is_own_bank) AS on_us,
                   sum(d.withdrawals) FILTER (WHERE NOT a.is_own_bank AND a.country = 'Jordan') AS off_us,
                   round(sum(d.fee_income_jod) FILTER (WHERE NOT a.is_own_bank AND a.country = 'Jordan')) AS off_us_fees_jod
                   FROM agg_atm_daily d JOIN dim_atm a USING (atm_key) GROUP BY 1 ORDER BY 1""")


@app.get("/api/competitors")
def competitors(frm: int = R["frm"], to: int = R["to"]):
    return _competitors(frm, to)


@lru_cache(maxsize=64)
def _competitors(frm, to):
    a, b = ym_bounds(frm, to)
    return rows("""SELECT a.bank_name AS bank, sum(d.withdrawals)::INT AS withdrawals, round(sum(d.withdrawal_amount_jod)) AS amount_jod,
                   round(sum(d.fee_income_jod)) AS fees_jod, count(DISTINCT d.atm_key) AS atms_used
                   FROM agg_atm_daily d JOIN dim_atm a USING (atm_key)
                   WHERE NOT a.is_own_bank AND a.country = 'Jordan' AND d.date_key BETWEEN ? AND ?
                   GROUP BY 1 ORDER BY 2 DESC""", (a, b))


@app.get("/api/whitespace")
def whitespace(frm: int = R["frm"], to: int = R["to"]):
    return _whitespace(frm, to)


@lru_cache(maxsize=64)
def _whitespace(frm, to):
    a, b = ym_bounds(frm, to)
    return rows("""WITH own AS (SELECT district, count(*) FILTER (WHERE is_own_bank AND status <> 'Decommissioned') AS own_atms,
                                count(*) FILTER (WHERE NOT is_own_bank) AS competitor_atms,
                                avg(latitude) AS lat, avg(longitude) AS lon, any_value(city) AS city
                         FROM dim_atm WHERE country = 'Jordan' AND district <> 'Other Areas' GROUP BY 1),
                   use AS (SELECT a.district, sum(d.withdrawals) FILTER (WHERE NOT a.is_own_bank) AS off_us,
                                  sum(d.withdrawals) FILTER (WHERE a.is_own_bank) AS on_us,
                                  sum(d.fee_income_jod) FILTER (WHERE NOT a.is_own_bank) AS fees_jod
                           FROM agg_atm_daily d JOIN dim_atm a USING (atm_key)
                           WHERE a.country = 'Jordan' AND d.date_key BETWEEN ? AND ? GROUP BY 1)
                   SELECT own.*, coalesce(use.off_us, 0)::INT AS off_us, coalesce(use.on_us, 0)::INT AS on_us,
                          round(coalesce(use.fees_jod, 0)) AS fees_jod,
                          coalesce(use.off_us, 0) / nullif(coalesce(use.off_us, 0) + coalesce(use.on_us, 0), 0) AS off_us_share
                   FROM own LEFT JOIN use USING (district) ORDER BY off_us DESC""", (a, b))


@app.get("/api/rhythm")
def rhythm(frm: int = R["frm"], to: int = R["to"]):
    return _rhythm(frm, to)


@lru_cache(maxsize=64)
def _rhythm(frm, to):
    return rows("""SELECT iso_day_of_week AS dow, txn_hour AS hour, sum(withdrawals)::INT AS w
                   FROM agg_atm_hourly_monthly WHERE year_month_key BETWEEN ? AND ? GROUP BY 1, 2 ORDER BY 1, 2""", (frm, to))


@app.get("/api/daily")
def daily(frm: int = R["frm"], to: int = R["to"]):
    return _daily(frm, to)


@lru_cache(maxsize=64)
def _daily(frm, to):
    a, b = ym_bounds(frm, to)
    return rows("""SELECT d.date_key AS dk, strftime(dd.full_date, '%Y-%m-%d') AS date, sum(d.withdrawals)::INT AS w,
                   round(sum(d.withdrawal_amount_jod)) AS amt, any_value(dd.is_salary_day AND NOT dd.is_weekend) AS salary,
                   any_value(dd.is_weekend) AS weekend, any_value(dd.is_ramadan) AS ramadan, any_value(dd.holiday_name) AS holiday
                   FROM agg_atm_daily d JOIN dim_date dd USING (date_key) WHERE d.date_key BETWEEN ? AND ?
                   GROUP BY 1, 2 ORDER BY 1""", (a, b))


@app.get("/api/fraud/summary")
def fraud_summary(frm: int = R["frm"], to: int = R["to"]):
    return _fraud_summary(frm, to)


@lru_cache(maxsize=64)
def _fraud_summary(frm, to):
    a, b = ym_bounds(frm, to)
    by_rule = rows("""SELECT rule_code AS rule, sum(alerts)::INT AS alerts,
                      sum(alerts) FILTER (WHERE disposition = 'Confirmed Fraud')::INT AS confirmed,
                      sum(alerts) FILTER (WHERE disposition = 'False Positive')::INT AS false_positive,
                      sum(alerts) FILTER (WHERE disposition = 'Pending')::INT AS pending,
                      round(sum(loss_jod)) AS loss_jod, round(sum(recovered_jod)) AS recovered_jod
                      FROM agg_fraud_daily WHERE date_key BETWEEN ? AND ? GROUP BY 1 ORDER BY 2 DESC""", (a, b))
    monthly = rows("""SELECT date_key // 100 AS ym, sum(alerts)::INT AS alerts,
                      sum(alerts) FILTER (WHERE disposition = 'Confirmed Fraud')::INT AS confirmed, round(sum(loss_jod)) AS loss_jod
                      FROM agg_fraud_daily GROUP BY 1 ORDER BY 1""")
    return {"by_rule": by_rule, "monthly": monthly}


@app.get("/api/fraud/arcs")
def fraud_arcs(frm: int = R["frm"], to: int = R["to"], limit: int = Query(1200, le=5000)):
    return _fraud_arcs(frm, to, limit)


@lru_cache(maxsize=64)
def _fraud_arcs(frm, to, limit):
    a, b = ym_bounds(frm, to)
    return rows("""SELECT f.alert_id AS id, strftime(f.alert_timestamp, '%Y-%m-%d %H:%M') AS ts, f.disposition AS disp,
                   f.distance_km::DOUBLE AS km, f.minutes_between::DOUBLE AS mins, f.amount_at_risk::DOUBLE AS risk,
                   x.latitude AS lat1, x.longitude AS lon1, x.city AS city1, x.bank_name AS bank1,
                   y.latitude AS lat2, y.longitude AS lon2, y.city AS city2, y.bank_name AS bank2
                   FROM agg_fraud_travel_arcs f JOIN dim_atm x ON x.atm_key = f.from_atm_key JOIN dim_atm y ON y.atm_key = f.to_atm_key
                   WHERE f.date_key BETWEEN ? AND ? AND x.country = 'Jordan' AND y.country = 'Jordan'
                   ORDER BY hash(f.alert_id) LIMIT ?""", (a, b, limit))


@app.get("/api/fraud/hotspots")
def fraud_hotspots(frm: int = R["frm"], to: int = R["to"]):
    return _fraud_hotspots(frm, to)


@lru_cache(maxsize=64)
def _fraud_hotspots(frm, to):
    return rows("""SELECT f.atm_key AS k, a.bank_name AS bank, a.location_name AS name, a.district, a.city, a.latitude AS lat,
                   a.longitude AS lon, sum(f.alerts)::INT AS alerts,
                   sum(f.alerts) FILTER (WHERE f.disposition = 'Confirmed Fraud')::INT AS confirmed, round(sum(f.loss_jod)) AS loss_jod
                   FROM agg_fraud_atm_monthly f JOIN dim_atm a USING (atm_key)
                   WHERE f.rule_code = 'VELOCITY' AND a.country = 'Jordan' AND f.year_month_key BETWEEN ? AND ?
                   GROUP BY ALL ORDER BY alerts DESC LIMIT 25""", (frm, to))


@app.get("/api/atm/{key}")
def atm_detail(key: int):
    return _atm_detail(key)


@lru_cache(maxsize=512)
def _atm_detail(key):
    info = rows("""SELECT atm_key AS k, atm_id, bank_name AS bank, is_own_bank AS own, network, location_type, location_name,
                   address, city, district, governorate, latitude AS lat, longitude AS lon, status,
                   strftime(install_date, '%Y-%m-%d') AS installed, is_cash_deposit_enabled AS deposit, data_source, source_ref
                   FROM dim_atm WHERE atm_key = ?""", (key,))
    if not info:
        raise HTTPException(404, f"No ATM with key {key}")
    monthly = rows("""SELECT date_key // 100 AS ym, sum(withdrawals)::INT AS w, round(sum(fee_income_jod), 1) AS fee
                      FROM agg_atm_daily WHERE atm_key = ? GROUP BY 1 ORDER BY 1""", (key,))
    hours = rows("SELECT txn_hour AS hour, sum(withdrawals)::INT AS w FROM agg_atm_hourly WHERE atm_key = ? GROUP BY 1 ORDER BY 1", (key,))
    return {"info": info[0], "monthly": monthly, "hours": hours}


# ------------------------------------------------------------------ recommendations (coverage model)
RADIUS_KM = 1.0          # a JBSBank ATM "covers" demand within this distance
CAPTURE = 0.55           # share of covered off-us withdrawals expected to move to a new JBSBank ATM (assumption)
FEE_OFFUS = 0.5          # JOD per off-us withdrawal paid by the customer (same rule as the generator)


def _hav(lat1, lon1, lat2, lon2):
    import numpy as np
    r = np.pi / 180
    a = np.sin((lat2 - lat1) * r / 2) ** 2 + np.cos(lat1 * r) * np.cos(lat2 * r) * np.sin((lon2 - lon1) * r / 2) ** 2
    return 2 * 6371 * np.arcsin(np.sqrt(a))


@app.get("/api/reco")
def reco(frm: int = R["frm"], to: int = R["to"]):
    return _reco(frm, to)


@lru_cache(maxsize=32)
def _reco(frm, to):
    """Executive ATM plan: where to open, which JBSBank ATMs to relocate or close, where to add a machine."""
    import numpy as np
    a, b = ym_bounds(frm, to)
    months = (to // 100 - frm // 100) * 12 + (to % 100 - frm % 100) + 1
    per_year = 12 / months
    end = str(to * 100 + calendar.monthrange(to // 100, to % 100)[1])
    atm = rows("""SELECT a.atm_key AS k, a.bank_name AS bank, a.is_own_bank AS own, a.latitude AS lat, a.longitude AS lon,
                  a.location_name AS name, a.location_type AS type, a.city, a.district, a.status,
                  greatest(a.install_date, strptime(?, '%Y%m%d')::DATE) AS live_from,
                  least(coalesce(a.decommission_date, DATE '2030-01-01'), strptime(?, '%Y%m%d')::DATE) AS live_to,
                  coalesce(u.w, 0) AS w
                  FROM dim_atm a LEFT JOIN (SELECT atm_key, sum(withdrawals) AS w FROM agg_atm_daily
                                            WHERE date_key BETWEEN ? AND ? GROUP BY 1) u USING (atm_key)
                  WHERE a.country = 'Jordan'""", (str(a), end, a, b))
    own = [r for r in atm if r["own"] and r["status"] != "Decommissioned"]
    comp = [r for r in atm if not r["own"] and r["w"] > 0]
    allcomp = [r for r in atm if not r["own"]]
    if not own or not comp:
        return {"actions": [], "summary": {}, "params": {}}
    olat, olon = np.array([r["lat"] for r in own]), np.array([r["lon"] for r in own])
    clat, clon = np.array([r["lat"] for r in comp]), np.array([r["lon"] for r in comp])
    cw = np.array([r["w"] for r in comp], float) * per_year
    d_co = _hav(clat[:, None], clon[:, None], olat[None], olon[None])
    near_own = d_co.min(1)
    dcc = _hav(clat[:, None], clon[:, None], clat[None], clon[None])
    remaining = np.where(near_own > RADIUS_KM, cw, 0.0)
    on_us_year = sum(r["w"] for r in own) * per_year
    off_us_year = float(cw.sum())

    # ---- OPEN: greedy coverage of off-us demand with no JBSBank ATM within RADIUS_KM
    sites, first = [], None
    for rank in range(1, 9):
        score = (dcc <= RADIUS_KM) @ remaining
        i = int(score.argmax())
        first = first or float(score[i])
        if score[i] <= 0 or score[i] < 0.12 * first:
            break
        cover = (dcc[i] <= RADIUS_KM) & (remaining > 0)
        banks = {}
        for jj in np.where(cover)[0]:
            banks[comp[jj]["bank"]] = banks.get(comp[jj]["bank"], 0) + cw[jj]
        top = sorted(banks.items(), key=lambda x: -x[1])[:2]
        sites.append({"id": f"open-{rank}", "action": "Open", "rank": rank, "lat": comp[i]["lat"], "lon": comp[i]["lon"],
                      "city": comp[i]["city"], "district": comp[i]["district"], "place": comp[i]["district"] if comp[i]["district"] != "Other Areas" else comp[i]["city"],
                      "withdrawals_elsewhere": round(float(score[i])), "fees_paid_jod": round(float(score[i]) * FEE_OFFUS),
                      "competitor_atms": int(cover.sum()), "nearest_jbs_km": round(float(near_own[i]), 1),
                      "gain_withdrawals": round(float(score[i]) * CAPTURE), "fees_saved_jod": round(float(score[i]) * CAPTURE * FEE_OFFUS),
                      "top_banks": [k for k, _ in top]})
        remaining[dcc[i] <= RADIUS_KM] = 0

    # ---- JBSBank ATM utilisation (withdrawals per live day)
    util = np.array([r["w"] / max(1, (r["live_to"] - r["live_from"]).days) for r in own])
    med = float(np.median(util))
    doo = _hav(olat[:, None], olon[:, None], olat[None], olon[None])
    np.fill_diagonal(doo, np.inf)
    nn = doo.argmin(1)
    comp_near = (_hav(olat[:, None], olon[:, None], np.array([r["lat"] for r in allcomp])[None],
                      np.array([r["lon"] for r in allcomp])[None]) <= 0.5).sum(1)

    # ---- CLOSE / RELOCATE: off-site ATMs used far below the network median (branch ATMs stay with their branch)
    actions, free_sites = [], list(sites)
    for i in np.argsort(util):
        r = own[i]
        if util[i] >= 0.4 * med:
            break
        if r["type"] == "Branch":
            continue
        base = {"k": r["k"], "lat": r["lat"], "lon": r["lon"], "city": r["city"], "district": r["district"],
                "place": r["district"] if r["district"] != "Other Areas" else r["city"], "name": r["name"], "type": r["type"],
                "per_day": round(float(util[i]), 1), "median_per_day": round(med, 1), "competitors_500m": int(comp_near[i]),
                "nearest_jbs_km": round(float(doo[i, nn[i]]), 1), "nearest_jbs_name": own[nn[i]]["name"],
                "nearest_jbs_per_day": round(float(util[nn[i]]), 1)}
        near_site = [t for t in free_sites if _hav(r["lat"], r["lon"], t["lat"], t["lon"]) <= 3.0]
        if near_site or (doo[i, nn[i]] > 1.2 and free_sites):
            t = near_site[0] if near_site else free_sites[0]      # short move to a nearby gap first, else the best open gap
            free_sites.remove(t)
            t["relocated_from"] = r["name"]
            actions.append({**base, "id": f"move-{r['k']}", "action": "Relocate",
                            "to": {"id": t["id"], "place": t["place"], "city": t["city"], "lat": t["lat"], "lon": t["lon"],
                                   "gain_withdrawals": t["gain_withdrawals"]}})
        elif not any(_hav(r["lat"], r["lon"], t["lat"], t["lon"]) <= 3.0 for t in sites):
            # another JBSBank ATM nearby, or no gap left; never close inside an area we are expanding into
            actions.append({**base, "id": f"close-{r['k']}", "action": "Close"})

    # ---- ADD A MACHINE: JBSBank ATMs running at more than twice the median
    for i in np.argsort(-util)[:4]:
        if util[i] < 2 * med:
            break
        r = own[i]
        actions.append({"id": f"add-{r['k']}", "action": "Add", "k": r["k"], "lat": r["lat"], "lon": r["lon"], "city": r["city"],
                        "district": r["district"], "place": r["name"], "name": r["name"], "type": r["type"],
                        "per_day": round(float(util[i]), 1), "median_per_day": round(med, 1)})

    gain = sum(s["gain_withdrawals"] for s in sites)
    total = on_us_year + off_us_year
    return {"actions": sites + actions,
            "summary": {"open": len(sites), "relocate": sum(x["action"] == "Relocate" for x in actions),
                        "close": sum(x["action"] == "Close" for x in actions), "add": sum(x["action"] == "Add" for x in actions),
                        "on_us_share_now": on_us_year / total if total else None,
                        "on_us_share_after": (on_us_year + gain) / total if total else None,
                        "gain_withdrawals": gain, "fees_saved_jod": round(gain * FEE_OFFUS),
                        "unserved_per_year": round(float(np.where(near_own > RADIUS_KM, cw, 0).sum())),
                        "own_atms": len(own), "median_per_day": round(med, 1)},
            "params": {"radius_km": RADIUS_KM, "capture_rate": CAPTURE, "fee_jod": FEE_OFFUS}}


@app.get("/api/demand")
def demand(frm: int = R["frm"], to: int = R["to"]):
    return _demand(frm, to)


@lru_cache(maxsize=32)
def _demand(frm, to):
    a, b = ym_bounds(frm, to)
    return rows("""SELECT a.latitude AS lat, a.longitude AS lon, sum(d.withdrawals)::INT AS w
                   FROM agg_atm_daily d JOIN dim_atm a USING (atm_key)
                   WHERE NOT a.is_own_bank AND a.country = 'Jordan' AND d.date_key BETWEEN ? AND ? GROUP BY 1, 2""", (a, b))


# ------------------------------------------------------------------ static front-end
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = DIST / path
        return FileResponse(f if path and f.is_file() else DIST / "index.html")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"GeoATM running at http://localhost:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
