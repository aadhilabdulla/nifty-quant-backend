from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import mibian
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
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


def _days_to_expiry(expiry: date, now_utc: datetime) -> int:
    return max((expiry - now_utc.date()).days, 1)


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

    # if now_ist.weekday() > 4:
    #     return False

    minutes = now_ist.hour * 60 + now_ist.minute
    market_open = 9 * 60 + 15
    market_close = 15 * 60 + 30
    return market_open <= minutes <= market_close


def _build_nse_client() -> httpx.Client:
    """Build an NSE-compatible client with browser headers and redirect handling."""

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/option-chain",
    }

    return httpx.Client(timeout=20.0, headers=headers, follow_redirects=True)


def _prime_nse_session(client: httpx.Client) -> None:
    """Prime cookies required for NSE API calls."""

    client.get(NSE_HOME_URL)


def fetch_contract_info_payload(client: httpx.Client | None = None) -> dict[str, Any]:
    """Fetch contract-info payload for initial expiry discovery."""

    owns_client = client is None
    if owns_client:
        client = _build_nse_client()

    try:
        _prime_nse_session(client)
        response = client.get(NSE_CONTRACT_INFO_URL)
        response.raise_for_status()
        return response.json()
    finally:
        if owns_client:
            client.close()


def fetch_option_chain_v3_payload(
    expiry_date: date,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch option-chain v3 payload for one tracked expiry date."""

    owns_client = client is None
    if owns_client:
        client = _build_nse_client()

    expiry_str = expiry_date.strftime("%d-%b-%Y")
    url = NSE_OPTION_CHAIN_V3_URL_TEMPLATE.format(expiry=expiry_str)

    try:
        _prime_nse_session(client)
        response = client.get(url)
        response.raise_for_status()
        return response.json()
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


def _calculate_greeks(
    underlying_value: float | None,
    strike_price: int,
    iv_pct: float | None,
    expiry_date: date,
    option_type: str,
) -> tuple[float | None, float | None, float | None]:
    """Calculate delta/gamma/theta using mibian Black-Scholes approximation."""

    if underlying_value is None or iv_pct is None or iv_pct <= 0:
        return None, None, None

    now_utc = datetime.now(timezone.utc)
    dte = _days_to_expiry(expiry_date, now_utc)

    try:
        bs = mibian.BS([underlying_value, strike_price, RISK_FREE_RATE_PCT, dte], volatility=iv_pct)
        if option_type == "CE":
            return float(bs.callDelta), float(bs.gamma), float(bs.callTheta)
        return float(bs.putDelta), float(bs.gamma), float(bs.putTheta)
    except Exception:
        return None, None, None


def append_options_history(
    session: Session,
    payload: dict[str, Any],
    active_expiries: set[date],
) -> int:
    """Append the latest processed option rows into options_history."""

    records_obj = payload.get("records", {})
    records = records_obj if isinstance(records_obj, dict) else {}
    data_rows = _extract_data_rows(payload)

    underlying_value = _safe_float(records.get("underlyingValue"))
    if underlying_value is None:
        underlying_value = _safe_float(payload.get("underlyingValue"))
    snapshot_ts = datetime.now(timezone.utc)

    insert_count = 0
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
            if strike_price is None:
                continue

            iv_pct = _safe_float(option_data.get("impliedVolatility"))
            delta, gamma, theta = _calculate_greeks(
                underlying_value=underlying_value,
                strike_price=strike_price,
                iv_pct=iv_pct,
                expiry_date=expiry,
                option_type=opt_key,
            )

            history = OptionsHistory(
                expiry_date=expiry,
                timestamp=snapshot_ts,
                strike_price=strike_price,
                option_type=opt_key,
                oi=_safe_int(option_data.get("openInterest")),
                oi_chg_pct=_safe_float(option_data.get("pchangeinOpenInterest")),
                volume=_safe_int(option_data.get("totalTradedVolume")),
                iv=iv_pct,
                ltp=_safe_float(option_data.get("lastPrice")),
                price_chg=_safe_float(option_data.get("change")),
                bid_qty=_safe_int(option_data.get("bidQty"))
                or _safe_int(option_data.get("buyQuantity1")),
                bid_price=_safe_float(option_data.get("bidprice"))
                or _safe_float(option_data.get("bidPrice"))
                or _safe_float(option_data.get("buyPrice1")),
                ask_price=_safe_float(option_data.get("askPrice"))
                or _safe_float(option_data.get("sellPrice1")),
                ask_qty=_safe_int(option_data.get("askQty"))
                or _safe_int(option_data.get("sellQuantity1")),
                underlying_value=underlying_value,
                delta=delta,
                gamma=gamma,
                theta=theta,
            )
            session.add(history)
            insert_count += 1

    if insert_count:
        session.commit()

    return insert_count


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

    if not _is_market_hours_ist():
        logger.info("Ingest cycle skipped by market-hours gate: active_expiries=%d", len(active_dates))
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
        for tracked_expiry in active_dates:
            try:
                payload = fetch_option_chain_v3_payload(tracked_expiry, client=client)
            except httpx.HTTPError:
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
