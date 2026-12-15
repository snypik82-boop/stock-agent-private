"""Persistent, provider-neutral storage for normalized historical series."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from .history import HistoricalBar, HistoricalSeries


class HistoryStoreError(Exception):
    """Raised when normalized history cannot be persisted or loaded."""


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
                    """
                )
        except sqlite3.Error as exc:
            raise HistoryStoreError("could not initialize history store") from exc
