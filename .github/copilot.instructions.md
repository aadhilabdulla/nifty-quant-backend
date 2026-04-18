# Backend Specification: Nifty Quant Engine

## 1. System Architecture

The backend is built with **FastAPI** and **PostgreSQL**. It uses a "Master-Detail" database relationship to manage high-frequency options data with automatic cleanup. The system tracks only the **NIFTY 50** index.

### Database Schema (PostgreSQL)

**Table A: `active_expiries` (The Master / Menu)**

* `expiry_date`: DATE (Primary Key)
* `last_updated`: TIMESTAMP

**Table B: `options_history` (The Detail / Time-Series Log)**

* `id`: BIGINT (Primary Key, Auto-increment)
* `expiry_date`: DATE (Foreign Key referencing `active_expiries.expiry_date` ON DELETE CASCADE)
* `timestamp`: TIMESTAMP (Indexed for time-series queries)
* `strike_price`: INT (Indexed)
* `option_type`: VARCHAR(2) -- MUST be either 'CE' or 'PE'
* `oi`: INT
* `oi_chg_pct`: FLOAT -- Mapped from NSE `pchangeinOpenInterest`
* `volume`: INT
* `iv`: FLOAT
* `ltp`: FLOAT
* `price_chg`: FLOAT -- Mapped from NSE `change`
* `bid_qty`: INT -- Mapped from NSE `bidQty`
* `bid_price`: FLOAT -- Mapped from NSE `bidprice`
* `ask_price`: FLOAT -- Mapped from NSE `askPrice`
* `ask_qty`: INT -- Mapped from NSE `askQty`
* `underlying_value`: FLOAT -- The Nifty Spot Price at that timestamp
* `delta`: FLOAT
* `gamma`: FLOAT
* `theta`: FLOAT

---

## 2. The Logic Flow (Cron Job)

**Frequency:** Every 3 minutes during market hours (09:15 - 15:30 IST).

### Step 1: Data Discovery & Sync

**Target API:** `https://www.nseindia.com/api/option-chain-contract-info?symbol=NIFTY`

1. Fetch the Nifty Option Chain JSON from the Target API.
2. Extract the top 5 upcoming `expiryDates` from the `records` object.
3. **Sync Table A (Active Expiries):**
    * **Cold Start Condition:** Query Table A. If it is completely empty (first run), immediately INSERT the extracted top 5 dates.
    * **Ongoing Sync (3-Minute Loop):** If Table A is NOT empty, use Set operations to compare the new top 5 dates (`api_set`) with the dates currently in the database (`db_set`):
        * Calculate `dates_to_delete = db_set - api_set`. DELETE these from Table A. *(Note: This automatically triggers the `ON DELETE CASCADE` constraint on Table B, purging the heavy historical data for expired contracts).*
        * Calculate `dates_to_insert = api_set - db_set`. INSERT these new dates into Table A.

### Step 2: Processing & Greeks Calculation

1. Extract the `underlyingValue` (Nifty Spot Price).
2. Filter the JSON data for only the 5 dates currently present in `active_expiries`.
3. For each strike price in those 5 expiries, process both the **CE** (Call) and **PE** (Put) objects separately:

    * Calculate **Delta, Gamma, and Theta** using the Black-Scholes model (e.g., via the `mibian` Python library). Use a risk-free rate of **7% (0.07)**.
    * Map the raw NSE data (bid, ask, changes, etc.) to the schema variables.
4. **Append to Table B:** INSERT the calculated rows into `options_history`. (Do not update/replace; this is an append-only time-series insert).

---

## 3. API Endpoints (FastAPI)

The frontend React app will consume these endpoints:

* `GET /api/expiries`: Returns the current 5 tracked dates from Table A.
* `GET /api/chain/{expiry_date}`: Returns the latest 3-minute snapshot for the standard Option Chain table view.
* `GET /api/analytics/graph`: Accepts query parameters (e.g., `strike_range`, `metric`) and returns time-series data. It must be capable of returning summed metrics (like total OI for CE vs PE) across a defined combined range of strikes.

---

## 4. Operational Requirements

* **Data Retention Backup:** While Cascade Delete handles expired contracts, Table B must have an additional **7-day TTL** (Time To Live). A daily cleanup script (or TimescaleDB policy) should purge any rows in Table B where `timestamp < NOW() - INTERVAL '7 days'`.
* **NSE Anti-Scraping:** Requests to the NSE API MUST include a standard browser `User-Agent` and manage cookies via a session. The script should perform an initial `GET` to the main `nseindia.com` homepage to grab a valid session cookie before hitting the API endpoints.
* **Performance:** The Greeks calculation loop must be fast. If calculation latency exceeds 1 second, refactor to use vectorized operations (like `numpy` or `pandas`) before database insertion.
