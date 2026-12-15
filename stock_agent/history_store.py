"""Persistent, provider-neutral storage for normalized historical series."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .history import HistoricalBar, HistoricalSeries


class HistoryStoreError(Exception):
    """Raised when normalized history cannot be persisted or loaded."""


@dataclass(frozen=True)
class ScanState:
    symbol: str
    last_success_at: datetime | None
    last_bar_date: date | None
    last_attempt_at: datetime | None
    last_failure_classification: str | None
    next_retry_at: datetime | None
    last_source: str | None


class SQLiteHistoryStore:
    """Store normalized bars and provenance in a local SQLite database.

    API keys and raw provider responses are never stored. Each operation opens
    its own connection so the store is safe to use from scheduled workers.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        if str(self._path) != ":memory:":
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def save(self, series: HistoricalSeries) -> None:
        """Atomically replace one source/symbol series and its bars."""

        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO history_series (
                        symbol, source, retrieved_at, price_basis,
                        timestamp_semantics, freshness, caveats, fallback_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol, source) DO UPDATE SET
                        retrieved_at=excluded.retrieved_at,
                        price_basis=excluded.price_basis,
                        timestamp_semantics=excluded.timestamp_semantics,
                        freshness=excluded.freshness,
                        caveats=excluded.caveats,
                        fallback_reason=excluded.fallback_reason
                    """,
                    (
                        series.symbol,
                        series.source,
                        series.retrieved_at.isoformat(),
                        series.price_basis,
                        series.timestamp_semantics,
                        series.freshness,
                        json.dumps(series.caveats),
                        series.fallback_reason,
                    ),
                )
                connection.execute(
                    "DELETE FROM history_bars WHERE symbol = ? AND source = ?",
                    (series.symbol, series.source),
                )
                connection.executemany(
                    """
                    INSERT INTO history_bars (
                        symbol, source, session_date, timestamp,
                        timestamp_timezone, open, high, low, close, volume
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            series.symbol,
                            series.source,
                            bar.session_date.isoformat(),
                            bar.timestamp,
                            bar.timestamp_timezone,
                            bar.open,
                            bar.high,
                            bar.low,
                            bar.close,
                            bar.volume,
                        )
                        for bar in series.bars
                    ],
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not save historical series") from exc

    def load(
        self,
        symbol: str,
        *,
        source: str = "alpha_vantage",
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> HistoricalSeries | None:
        """Load one series, optionally restricting the returned bar range."""

        normalized_symbol = symbol.strip().upper()
        try:
            with self._connect() as connection:
                series_row = connection.execute(
                    """
                    SELECT symbol, source, retrieved_at, price_basis,
                           timestamp_semantics, freshness, caveats, fallback_reason
                    FROM history_series
                    WHERE symbol = ? AND source = ?
                    """,
                    (normalized_symbol, source),
                ).fetchone()
                if series_row is None:
                    return None
                clauses = ["symbol = ?", "source = ?"]
                parameters: list[object] = [normalized_symbol, source]
                if from_date is not None:
                    clauses.append("session_date >= ?")
                    parameters.append(from_date.isoformat())
                if to_date is not None:
                    clauses.append("session_date <= ?")
                    parameters.append(to_date.isoformat())
                bars = connection.execute(
                    f"""
                    SELECT session_date, timestamp, timestamp_timezone,
                           open, high, low, close, volume
                    FROM history_bars
                    WHERE {' AND '.join(clauses)}
                    ORDER BY session_date ASC
                    """,
                    parameters,
                ).fetchall()
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not load historical series") from exc

        try:
            caveats = tuple(json.loads(series_row[6]))
            retrieved_at = datetime.fromisoformat(series_row[2])
            historical_bars = tuple(
                HistoricalBar(
                    session_date=date.fromisoformat(row[0]),
                    timestamp=row[1],
                    timestamp_timezone=row[2],
                    open=row[3],
                    high=row[4],
                    low=row[5],
                    close=row[6],
                    volume=row[7],
                )
                for row in bars
            )
        except (TypeError, ValueError, json.JSONDecodeError, IndexError) as exc:
            raise HistoryStoreError("stored historical series is malformed") from exc
        return HistoricalSeries(
            symbol=series_row[0],
            bars=historical_bars,
            source=series_row[1],
            price_basis=series_row[3],
            timestamp_semantics=series_row[4],
            caveats=caveats,
            fallback_reason=series_row[7],
            retrieved_at=retrieved_at,
            freshness=series_row[5],
        )

    def load_many(self, symbols: list[str] | tuple[str, ...], *, source: str = "alpha_vantage") -> dict[str, HistoricalSeries]:
        """Load all available requested series without making provider calls."""

        loaded: dict[str, HistoricalSeries] = {}
        for symbol in symbols:
            result = self.load(symbol, source=source)
            if result is not None:
                loaded[result.symbol] = result
        return loaded

    def start_scan(self, run_id: str, run_date: date, started_at: datetime) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO scan_runs (run_id, run_date, started_at, status)
                    VALUES (?, ?, ?, 'running')
                    """,
                    (run_id, run_date.isoformat(), started_at.isoformat()),
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not start scan run") from exc

    def complete_scan(
        self,
        run_id: str,
        *,
        completed_at: datetime,
        status: str,
        requested_count: int,
        success_count: int,
        failure_count: int,
        skipped_count: int,
        deferred_count: int,
    ) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    UPDATE scan_runs
                    SET completed_at = ?, status = ?, requested_count = ?,
                        success_count = ?, failure_count = ?, skipped_count = ?,
                        deferred_count = ?
                    WHERE run_id = ?
                    """,
                    (
                        completed_at.isoformat(),
                        status,
                        requested_count,
                        success_count,
                        failure_count,
                        skipped_count,
                        deferred_count,
                        run_id,
                    ),
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not complete scan run") from exc

    def record_attempt(
        self,
        run_id: str,
        symbol: str,
        *,
        attempted_at: datetime,
        status: str,
        source: str | None = None,
        latest_bar_date: date | None = None,
        error_type: str | None = None,
        error_classification: str | None = None,
        next_retry_at: datetime | None = None,
    ) -> None:
        normalized_symbol = symbol.strip().upper()
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO scan_attempts (
                        run_id, symbol, attempted_at, status, source,
                        latest_bar_date, error_type, error_classification
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        normalized_symbol,
                        attempted_at.isoformat(),
                        status,
                        source,
                        latest_bar_date.isoformat() if latest_bar_date else None,
                        error_type,
                        error_classification,
                    ),
                )
                if status == "success":
                    connection.execute(
                        """
                        INSERT INTO scan_state (
                            symbol, last_success_at, last_bar_date,
                            last_attempt_at, last_failure_classification,
                            next_retry_at, last_source
                        ) VALUES (?, ?, ?, ?, NULL, NULL, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            last_success_at=excluded.last_success_at,
                            last_bar_date=excluded.last_bar_date,
                            last_attempt_at=excluded.last_attempt_at,
                            last_failure_classification=NULL,
                            next_retry_at=NULL,
                            last_source=excluded.last_source
                        """,
                        (
                            normalized_symbol,
                            attempted_at.isoformat(),
                            latest_bar_date.isoformat() if latest_bar_date else None,
                            attempted_at.isoformat(),
                            source,
                        ),
                    )
                elif status == "failure":
                    connection.execute(
                        """
                        INSERT INTO scan_state (
                            symbol, last_success_at, last_bar_date,
                            last_attempt_at, last_failure_classification,
                            next_retry_at, last_source
                        ) VALUES (?, NULL, NULL, ?, ?, ?, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            last_attempt_at=excluded.last_attempt_at,
                            last_failure_classification=excluded.last_failure_classification,
                            next_retry_at=excluded.next_retry_at,
                            last_source=excluded.last_source
                        """,
                        (
                            normalized_symbol,
                            attempted_at.isoformat(),
                            error_classification,
                            next_retry_at.isoformat() if next_retry_at else None,
                            source,
                        ),
                    )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not record scan attempt") from exc

    def get_scan_states(self, symbols: list[str] | tuple[str, ...]) -> dict[str, ScanState]:
        normalized_symbols = tuple(symbol.strip().upper() for symbol in symbols)
        if not normalized_symbols:
            return {}
        placeholders = ",".join("?" for _ in normalized_symbols)
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    f"""
                    SELECT symbol, last_success_at, last_bar_date,
                           last_attempt_at, last_failure_classification,
                           next_retry_at, last_source
                    FROM scan_state
                    WHERE symbol IN ({placeholders})
                    """,
                    normalized_symbols,
                ).fetchall()
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not load scan state") from exc
        return {
            row[0]: ScanState(
                symbol=row[0],
                last_success_at=_parse_datetime(row[1]),
                last_bar_date=date.fromisoformat(row[2]) if row[2] else None,
                last_attempt_at=_parse_datetime(row[3]),
                last_failure_classification=row[4],
                next_retry_at=_parse_datetime(row[5]),
                last_source=row[6],
            )
            for row in rows
        }

    def acquire_scan_lock(self, owner: str, now: datetime, lease_seconds: int = 3600) -> bool:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        lease_datetime = datetime.fromtimestamp(
            now.timestamp() + lease_seconds,
            tz=now.tzinfo,
        )
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT owner, lease_until FROM scan_lock WHERE lock_name = 'history_scan'"
                ).fetchone()
                existing_until = _parse_datetime(row[1]) if row else None
                if row and row[0] != owner and existing_until and existing_until > now:
                    return False
                connection.execute(
                    """
                    INSERT INTO scan_lock (lock_name, owner, lease_until)
                    VALUES ('history_scan', ?, ?)
                    ON CONFLICT(lock_name) DO UPDATE SET
                        owner=excluded.owner, lease_until=excluded.lease_until
                    """,
                    (owner, lease_datetime.isoformat()),
                )
                return True
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not acquire scan lock") from exc

    def release_scan_lock(self, owner: str) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    "DELETE FROM scan_lock WHERE lock_name = 'history_scan' AND owner = ?",
                    (owner,),
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not release scan lock") from exc

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        try:
            with self._connect() as connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS history_series (
                        symbol TEXT NOT NULL,
                        source TEXT NOT NULL,
                        retrieved_at TEXT NOT NULL,
                        price_basis TEXT NOT NULL,
                        timestamp_semantics TEXT NOT NULL,
                        freshness TEXT NOT NULL,
                        caveats TEXT NOT NULL,
                        fallback_reason TEXT,
                        PRIMARY KEY (symbol, source)
                    );
                    CREATE TABLE IF NOT EXISTS history_bars (
                        symbol TEXT NOT NULL,
                        source TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        timestamp INTEGER,
                        timestamp_timezone TEXT,
                        open REAL NOT NULL,
                        high REAL NOT NULL,
                        low REAL NOT NULL,
                        close REAL NOT NULL,
                        volume REAL NOT NULL,
                        PRIMARY KEY (symbol, source, session_date),
                        FOREIGN KEY (symbol, source)
                            REFERENCES history_series(symbol, source)
                            ON DELETE CASCADE
                    );
                    CREATE TABLE IF NOT EXISTS scan_runs (
                        run_id TEXT PRIMARY KEY,
                        run_date TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        completed_at TEXT,
                        status TEXT NOT NULL,
                        requested_count INTEGER NOT NULL DEFAULT 0,
                        success_count INTEGER NOT NULL DEFAULT 0,
                        failure_count INTEGER NOT NULL DEFAULT 0,
                        skipped_count INTEGER NOT NULL DEFAULT 0,
                        deferred_count INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS scan_attempts (
                        run_id TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        attempted_at TEXT NOT NULL,
                        status TEXT NOT NULL,
                        source TEXT,
                        latest_bar_date TEXT,
                        error_type TEXT,
                        error_classification TEXT,
                        PRIMARY KEY (run_id, symbol),
                        FOREIGN KEY (run_id) REFERENCES scan_runs(run_id)
                            ON DELETE CASCADE
                    );
                    CREATE TABLE IF NOT EXISTS scan_state (
                        symbol TEXT PRIMARY KEY,
                        last_success_at TEXT,
                        last_bar_date TEXT,
                        last_attempt_at TEXT,
                        last_failure_classification TEXT,
                        next_retry_at TEXT,
                        last_source TEXT
                    );
                    CREATE TABLE IF NOT EXISTS scan_lock (
                        lock_name TEXT PRIMARY KEY,
                        owner TEXT NOT NULL,
                        lease_until TEXT NOT NULL
                    );
                    """
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not initialize history store") from exc


def _parse_datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
