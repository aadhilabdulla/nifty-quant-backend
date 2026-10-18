from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import mibian
import numpy as np
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from scipy.stats import norm
from sqlalchemy.engine import CursorResult
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import ActiveExpiry, OptionsHistory

# Cold-start discovery endpoint.
NSE_CONTRACT_INFO_URL = "https://www.nseindia.com/api/option-chain-contract-info?symbol=NIFTY"
# Recurring ingestion endpoint (called per tracked expiry).
NSE_OPTION_CHAIN_V3_URL_TEMPLATE = (
    "https://www.nseindia.com/api/option-chain-v3?type=Indices&symbol=NIFTY&expiry={expiry}"
)
NSE_HOME_URL = "https://www.nseindia.com/"
NSE_OPTION_CHAIN_PAGE_URL = "https://www.nseindia.com/option-chain"
RISK_FREE_RATE_PCT = 7.0
IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger(__name__)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)
logger.propagate = False


def _parse_expiry_date(raw_value: str) -> date:
    for fmt in ("%d-%b-%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw_value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported expiry date format: {raw_value}")


def _days_to_expiry(expiry: date, ref_time: datetime | None = None) -> int:
    """Calculate days to expiry based on Indian Standard Time calendar date."""
    if ref_time is None:
        today_date = datetime.now(IST).date()
    else:
        if ref_time.tzinfo is not None:
            today_date = ref_time.astimezone(IST).date()
        else:
            today_date = ref_time.date()
    return max((expiry - today_date).days, 1)


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_market_hours_ist(now_ist: datetime | None = None) -> bool:
    """Return True only during NSE cash market hours on weekdays."""

    if now_ist is None:
        now_ist = datetime.now(IST)

    if now_ist.weekday() > 4:
        return False

    minutes = now_ist.hour * 60 + now_ist.minute
    market_open = 9 * 60 + 15
    market_close = 15 * 60 + 30
    return market_open <= minutes <= market_close


# Market hours gate state. When True (default), ingestion is restricted to 09:15-15:30 IST Mon-Fri.
# When False, market hours check is bypassed and ingestion runs 24/7 on each scheduler cycle.
ENFORCE_MARKET_HOURS: bool = True


def set_market_hours_enforcement(enabled: bool) -> bool:
    """Set market hours enforcement state."""
    global ENFORCE_MARKET_HOURS
    ENFORCE_MARKET_HOURS = enabled
    logger.info("Market hours enforcement set to: %s", ENFORCE_MARKET_HOURS)
    return ENFORCE_MARKET_HOURS


def toggle_market_hours_enforcement() -> bool:
    """Toggle market hours enforcement state."""
    global ENFORCE_MARKET_HOURS
    ENFORCE_MARKET_HOURS = not ENFORCE_MARKET_HOURS
    logger.info("Market hours enforcement toggled to: %s", ENFORCE_MARKET_HOURS)
    return ENFORCE_MARKET_HOURS


def get_market_hours_enforcement() -> bool:
    """Return whether market hours enforcement is enabled."""
    return ENFORCE_MARKET_HOURS


def should_run_ingest(now_ist: datetime | None = None) -> bool:
    """Return True if ingest should proceed based on gate enforcement and market time."""
    if not ENFORCE_MARKET_HOURS:
        return True
    return _is_market_hours_ist(now_ist)


USER_AGENTS = [
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.4.1 Safari/605.1.15"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) "
        "Gecko/20100101 Firefox/125.0"
    ),
]


def _build_nse_client(user_agent: str | None = None) -> httpx.Client:
    """Build an NSE-compatible client with modern browser headers, compression, and redirect handling."""

    ua = user_agent or random.choice(USER_AGENTS)
    headers = {
        "User-Agent": ua,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Referer": "https://www.nseindia.com/option-chain",
        "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"macOS"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Connection": "keep-alive",
    }

    return httpx.Client(timeout=25.0, headers=headers, follow_redirects=True)


def _prime_nse_session(client: httpx.Client, force: bool = False) -> bool:
    """Prime session cookies required for NSE API calls."""

    if not force and len(client.cookies) > 0:
        return True

    if force:
        client.cookies.clear()

    try:
        client.get(
            NSE_HOME_URL,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
            },
            timeout=15.0,
        )
        client.get(
            NSE_OPTION_CHAIN_PAGE_URL,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": NSE_HOME_URL,
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin",
            },
            timeout=15.0,
        )
        logger.info("NSE session primed successfully (cookies=%d)", len(client.cookies))
        return True
    except Exception as exc:
        logger.warning("NSE session priming encountered error: %s", exc)
        return False


def _request_with_retry(
    client: httpx.Client,
    url: str,
    max_retries: int = 3,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Execute GET request with automatic session re-priming, error classification, and exponential backoff."""

    _prime_nse_session(client)

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            response = client.get(url, timeout=timeout)
            if response.status_code == 200:
                try:
                    data = response.json()
                    if isinstance(data, dict) and data:
                        return data
                    logger.warning("Attempt %d/%d: Empty or non-dict JSON from %s", attempt, max_retries, url)
                except (json.JSONDecodeError, ValueError) as json_err:
                    logger.warning(
                        "Attempt %d/%d: Failed to parse JSON response from %s: %s",
                        attempt,
                        max_retries,
                        url,
                        json_err,
                    )
            elif response.status_code in (401, 403, 429):
                logger.warning(
                    "Attempt %d/%d: HTTP %d from %s (anti-bot / rate-limit challenge)",
                    attempt,
                    max_retries,
                    response.status_code,
                    url,
                )
            else:
                logger.warning(
                    "Attempt %d/%d: Unexpected HTTP %d from %s",
                    attempt,
                    max_retries,
                    response.status_code,
                    url,
                )

        except (httpx.RequestError, httpx.TimeoutException) as req_err:
            last_error = req_err
            logger.warning("Attempt %d/%d: Network error fetching %s: %s", attempt, max_retries, url, req_err)

        if attempt < max_retries:
            _prime_nse_session(client, force=True)
            backoff_secs = (1.5 ** attempt) + random.uniform(0.3, 0.8)
            logger.info("Retrying %s in %.2f seconds (attempt %d/%d)...", url, backoff_secs, attempt + 1, max_retries)
            time.sleep(backoff_secs)

    if last_error:
        raise last_error
    raise httpx.HTTPError(f"Max retries ({max_retries}) exceeded for URL: {url}")


def fetch_contract_info_payload(client: httpx.Client | None = None) -> dict[str, Any]:
    """Fetch contract-info payload for initial expiry discovery with resilient retries."""

    owns_client = client is None
    if owns_client:
        client = _build_nse_client()

    try:
        return _request_with_retry(client, NSE_CONTRACT_INFO_URL)
    finally:
        if owns_client:
            client.close()


def fetch_option_chain_v3_payload(
    expiry_date: date,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch option-chain v3 payload for one tracked expiry date with resilient retries."""

    owns_client = client is None
    if owns_client:
        client = _build_nse_client()

    expiry_str = expiry_date.strftime("%d-%b-%Y")
    url = NSE_OPTION_CHAIN_V3_URL_TEMPLATE.format(expiry=expiry_str)

    try:
        return _request_with_retry(client, url)
    finally:
        if owns_client:
            client.close()


def _extract_top_expiry_dates(payload: dict[str, Any], limit: int = 5) -> list[date]:
    """Extract top expiry dates from NSE payload across known response shapes."""

    raw_expiries = payload.get("expiryDates", [])
    if not raw_expiries:
        records = payload.get("records", {})
        if isinstance(records, dict):
            raw_expiries = records.get("expiryDates", [])

    parsed_expiries: list[date] = []
    for raw_date in raw_expiries[:limit]:
        try:
            parsed_expiries.append(_parse_expiry_date(raw_date))
        except (TypeError, ValueError):
            continue

    return parsed_expiries


def _extract_data_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract option rows from known NSE response shapes."""

    records_obj = payload.get("records", {})
    records = records_obj if isinstance(records_obj, dict) else {}

    data_rows = records.get("data", [])
    if not data_rows:
        filtered = payload.get("filtered", {})
        if isinstance(filtered, dict):
            data_rows = filtered.get("data", [])

    return data_rows if isinstance(data_rows, list) else []


def _get_db_active_expiries(session: Session, limit: int = 5) -> list[date]:
    stmt = select(ActiveExpiry.expiry_date).order_by(ActiveExpiry.expiry_date.asc()).limit(limit)
    return list(session.scalars(stmt).all())


def ensure_active_expiries_initialized(session_factory: Callable[[], Session]) -> list[date]:
    """Cold-start init: if active_expiries is empty, seed with contract-info top 5 dates."""

    with session_factory() as session:
        existing = _get_db_active_expiries(session, limit=5)
        if existing:
            logger.info("Cold-start check: active_expiries already initialized with %d rows", len(existing))
            return existing

    logger.info("Cold-start check: active_expiries empty, fetching contract-info expiries")
    payload = fetch_contract_info_payload()
    parsed_expiries = _extract_top_expiry_dates(payload, limit=5)
    if not parsed_expiries:
        logger.warning("Cold-start fetch returned no expiry dates")
        return []

    with session_factory() as session:
        synced = sync_active_expiries(session, parsed_expiries)
        logger.info("Cold-start sync complete: synced %d expiries", len(synced))
        return synced


def sync_active_expiries(session: Session, top_expiry_dates: list[date]) -> list[date]:
    """Sync active_expiries using cold-start and set-diff logic."""

    stmt = select(ActiveExpiry.expiry_date)
    db_expiry_dates = set(session.scalars(stmt).all())
    api_set = set(top_expiry_dates)

    if not db_expiry_dates:
        for expiry in sorted(api_set):
            session.add(ActiveExpiry(expiry_date=expiry))
        session.commit()
        return sorted(api_set)

    dates_to_delete = db_expiry_dates - api_set
    dates_to_insert = api_set - db_expiry_dates

    if dates_to_delete:
        session.execute(delete(ActiveExpiry).where(ActiveExpiry.expiry_date.in_(dates_to_delete)))
    for expiry in sorted(dates_to_insert):
        session.add(ActiveExpiry(expiry_date=expiry))

    if dates_to_delete or dates_to_insert:
        session.commit()

    return sorted(api_set)


def compute_greeks_vectorized(
    underlying_value: float | None,
    strikes: np.ndarray,
    ivs: np.ndarray,
    dtes: np.ndarray,
    is_call: np.ndarray,
    risk_free_rate_pct: float = RISK_FREE_RATE_PCT,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Vectorized computation of Black-Scholes Delta, Gamma, and Theta.
    Returns:
        (deltas, gammas, thetas) as np.ndarray with np.nan for invalid entries.
    """
    n = len(strikes)
    deltas = np.full(n, np.nan, dtype=np.float64)
    gammas = np.full(n, np.nan, dtype=np.float64)
    thetas = np.full(n, np.nan, dtype=np.float64)

    if underlying_value is None or underlying_value <= 0 or n == 0:
        return deltas, gammas, thetas

    valid = (strikes > 0) & (ivs > 0) & np.isfinite(ivs) & np.isfinite(strikes)
    if not np.any(valid):
        return deltas, gammas, thetas

    s_v = float(underlying_value)
    k_v = strikes[valid].astype(np.float64)
    iv_v = ivs[valid].astype(np.float64) / 100.0
    dte_v = np.maximum(dtes[valid].astype(np.float64), 1.0)
    t_v = dte_v / 365.0
    r_v = risk_free_rate_pct / 100.0
    call_mask = is_call[valid]

    sqrt_t = np.sqrt(t_v)
    v_sqrt_t = iv_v * sqrt_t

    d1 = (np.log(s_v / k_v) + (r_v + 0.5 * iv_v**2) * t_v) / v_sqrt_t
    d2 = d1 - v_sqrt_t

    pdf_d1 = norm.pdf(d1)
    cdf_d1 = norm.cdf(d1)
    cdf_d2 = norm.cdf(d2)

    # Gamma (identical for Call and Put)
    gamma_calc = pdf_d1 / (s_v * v_sqrt_t)

    # Call / Put Delta
    delta_calc = np.where(call_mask, cdf_d1, cdf_d1 - 1.0)

    # Call / Put Theta (per day, divided by 365.0)
    exp_rt = np.exp(-r_v * t_v)
    theta_lead = - (s_v * pdf_d1 * iv_v) / (2.0 * sqrt_t)
    call_theta = (theta_lead - r_v * k_v * exp_rt * cdf_d2) / 365.0
    put_theta = (theta_lead + r_v * k_v * exp_rt * norm.cdf(-d2)) / 365.0
    theta_calc = np.where(call_mask, call_theta, put_theta)

    deltas[valid] = delta_calc
    gammas[valid] = gamma_calc
    thetas[valid] = theta_calc

    return deltas, gammas, thetas


def _calculate_greeks(
    underlying_value: float | None,
    strike_price: int,
    iv_pct: float | None,
    expiry_date: date,
    option_type: str,
) -> tuple[float | None, float | None, float | None]:
    """Calculate delta/gamma/theta for a single contract using Black-Scholes formulas."""

    if underlying_value is None or iv_pct is None or iv_pct <= 0 or strike_price <= 0:
        return None, None, None

    now_utc = datetime.now(timezone.utc)
    dte = _days_to_expiry(expiry_date, now_utc)

    d, g, t = compute_greeks_vectorized(
        underlying_value=underlying_value,
        strikes=np.array([strike_price], dtype=np.float64),
        ivs=np.array([iv_pct], dtype=np.float64),
        dtes=np.array([dte], dtype=np.float64),
        is_call=np.array([option_type == "CE"], dtype=bool),
    )

    delta = None if np.isnan(d[0]) else float(d[0])
    gamma = None if np.isnan(g[0]) else float(g[0])
    theta = None if np.isnan(t[0]) else float(t[0])
    return delta, gamma, theta


def append_options_history(
    session: Session,
    payload: dict[str, Any],
    active_expiries: set[date],
) -> int:
    """Append the latest processed option rows into options_history with vectorized Greeks calculation."""

    records_obj = payload.get("records", {})
    records = records_obj if isinstance(records_obj, dict) else {}
    data_rows = _extract_data_rows(payload)

    underlying_value = _safe_float(records.get("underlyingValue"))
    if underlying_value is None:
        underlying_value = _safe_float(payload.get("underlyingValue"))
    snapshot_ts = datetime.now(timezone.utc)

    # First pass: parse and filter candidate rows
    parsed_items: list[dict[str, Any]] = []
    strikes_list: list[float] = []
    ivs_list: list[float] = []
    dtes_list: list[float] = []
    is_call_list: list[bool] = []

    for row in data_rows:
        for opt_key in ("CE", "PE"):
            option_data = row.get(opt_key)
            if not isinstance(option_data, dict):
                continue

            raw_expiry = option_data.get("expiryDate") or row.get("expiryDate")
            if not raw_expiry:
                continue

            try:
                expiry = _parse_expiry_date(raw_expiry)
            except ValueError:
                continue

            if expiry not in active_expiries:
                continue

            strike_price = _safe_int(option_data.get("strikePrice"))
            if strike_price is None:
                strike_price = _safe_int(row.get("strikePrice"))
            if strike_price is None or strike_price <= 0:
                continue

            iv_pct = _safe_float(option_data.get("impliedVolatility")) or 0.0
            dte = _days_to_expiry(expiry, snapshot_ts)
            is_call = (opt_key == "CE")

            parsed_items.append({
                "expiry": expiry,
                "strike_price": strike_price,
                "option_type": opt_key,
                "option_data": option_data,
                "iv_pct": iv_pct if iv_pct > 0 else None,
            })
            strikes_list.append(float(strike_price))
            ivs_list.append(float(iv_pct))
            dtes_list.append(float(dte))
            is_call_list.append(is_call)

    if not parsed_items:
        return 0

    # Vectorized Greeks computation across the entire payload batch
    deltas, gammas, thetas = compute_greeks_vectorized(
        underlying_value=underlying_value,
        strikes=np.array(strikes_list, dtype=np.float64),
        ivs=np.array(ivs_list, dtype=np.float64),
        dtes=np.array(dtes_list, dtype=np.float64),
        is_call=np.array(is_call_list, dtype=bool),
        risk_free_rate_pct=RISK_FREE_RATE_PCT,
    )

    history_records: list[OptionsHistory] = []
    for idx, item in enumerate(parsed_items):
        option_data = item["option_data"]
        d = deltas[idx]
        g = gammas[idx]
        t = thetas[idx]

        history = OptionsHistory(
            expiry_date=item["expiry"],
            timestamp=snapshot_ts,
            strike_price=item["strike_price"],
            option_type=item["option_type"],
            oi=_safe_int(option_data.get("openInterest")),
            oi_chg_pct=_safe_float(option_data.get("pchangeinOpenInterest")),
            volume=_safe_int(option_data.get("totalTradedVolume")),
            iv=item["iv_pct"],
            ltp=_safe_float(option_data.get("lastPrice")),
            price_chg=_safe_float(option_data.get("change")),
            bid_qty=_safe_int(option_data.get("bidQty")) or _safe_int(option_data.get("buyQuantity1")),
            bid_price=_safe_float(option_data.get("bidprice"))
            or _safe_float(option_data.get("bidPrice"))
            or _safe_float(option_data.get("buyPrice1")),
            ask_price=_safe_float(option_data.get("askPrice")) or _safe_float(option_data.get("sellPrice1")),
            ask_qty=_safe_int(option_data.get("askQty")) or _safe_int(option_data.get("sellQuantity1")),
            underlying_value=underlying_value,
            delta=None if np.isnan(d) else float(d),
            gamma=None if np.isnan(g) else float(g),
            theta=None if np.isnan(t) else float(t),
        )
        history_records.append(history)

    session.add_all(history_records)
    session.commit()
    return len(history_records)


def cleanup_old_options_history(session: Session, ttl_days: int = 7) -> int:
    """Delete rows older than ttl_days from options_history."""

    cutoff = datetime.now(timezone.utc) - timedelta(days=ttl_days)
    result = session.execute(delete(OptionsHistory).where(OptionsHistory.timestamp < cutoff))
    deleted_rows = result.rowcount if isinstance(result, CursorResult) and result.rowcount is not None else 0
    session.commit()
    logger.info("TTL cleanup executed: deleted %d rows older than %d days", deleted_rows, ttl_days)
    return deleted_rows


def run_nifty_quant_cycle(session_factory: Callable[[], Session]) -> dict[str, int]:
    """Run one complete fetch-sync-process cycle."""

    logger.info("Ingest cycle started")
    active_dates = ensure_active_expiries_initialized(session_factory)

    if not should_run_ingest():
        logger.info(
            "Ingest cycle skipped by market-hours gate (enforce_market_hours=%s): active_expiries=%d",
            ENFORCE_MARKET_HOURS,
            len(active_dates),
        )
        return {
            "active_expiries": len(active_dates),
            "inserted_rows": 0,
        }

    if not active_dates:
        logger.warning("Ingest cycle skipped: no active expiries available")
        return {
            "active_expiries": 0,
            "inserted_rows": 0,
        }

    discovered_expiries: list[date] = []
    inserted_rows = 0

    with _build_nse_client() as client:
        _prime_nse_session(client)
        for i, tracked_expiry in enumerate(active_dates):
            if i > 0:
                time.sleep(random.uniform(0.3, 0.7))

            try:
                payload = fetch_option_chain_v3_payload(tracked_expiry, client=client)
            except Exception:
                logger.exception("v3 fetch failed for expiry=%s", tracked_expiry)
                continue

            data_len = len(_extract_data_rows(payload))
            logger.info("v3 fetch success: expiry=%s rows=%d", tracked_expiry, data_len)

            if not discovered_expiries:
                discovered_expiries = _extract_top_expiry_dates(payload, limit=5)
                logger.info("Discovered expiries from v3 payload: %d", len(discovered_expiries))

            with session_factory() as session:
                inserted_rows += append_options_history(session, payload, set(active_dates))

    if discovered_expiries:
        with session_factory() as session:
            active_dates = sync_active_expiries(session, discovered_expiries)
            logger.info("Synced active_expiries from v3: %d", len(active_dates))

    logger.info("Ingest cycle completed: active_expiries=%d inserted_rows=%d", len(active_dates), inserted_rows)

    return {
        "active_expiries": len(active_dates),
        "inserted_rows": inserted_rows,
    }


def run_daily_ttl_cleanup(session_factory: Callable[[], Session], ttl_days: int = 7) -> int:
    with session_factory() as session:
        return cleanup_old_options_history(session, ttl_days=ttl_days)


def create_scheduler(session_factory: Callable[[], Session]) -> BackgroundScheduler:
    """Create APScheduler jobs for 3-minute ingestion and daily TTL cleanup."""

    try:
        ensure_active_expiries_initialized(session_factory)
    except httpx.HTTPError:
        # If NSE is transiently unavailable at boot, interval job will retry.
        logger.exception("Cold-start initialization failed during scheduler creation")

    scheduler = BackgroundScheduler(timezone="Asia/Kolkata")

    scheduler.add_job(
        run_nifty_quant_cycle,
        trigger="interval",
        minutes=3,
        next_run_time=datetime.now(IST),
        kwargs={"session_factory": session_factory},
        id="nifty_quant_ingest_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    scheduler.add_job(
        run_daily_ttl_cleanup,
        trigger=CronTrigger(hour=0, minute=15),
        kwargs={"session_factory": session_factory, "ttl_days": 7},
        id="nifty_quant_ttl_cleanup_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    logger.info("Scheduler configured: ingest every 3 minutes, ttl cleanup daily at 00:15 IST")

    return scheduler
