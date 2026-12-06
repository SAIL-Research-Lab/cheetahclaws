"""CoinGecko ids for tickers whose id is not the lowercased ticker.

Both crypto fetchers turn a ticker into a CoinGecko coin id. Nano trades
as XNO, but its CoinGecko id is ``nano``: without a map entry the trading
fetcher refused XNO as an unknown coin and the monitor asked CoinGecko
for ``xno``, which is not a coin.
"""
from __future__ import annotations

from cheetahclaws.modular.trading.data import fetchers as trading_fetchers
from cheetahclaws.monitor import fetchers as monitor_fetchers


def test_trading_detects_xno_as_crypto():
    assert trading_fetchers.detect_market("XNO") == "crypto"
    assert trading_fetchers.detect_market("XNO-USDT") == "crypto"


def test_trading_current_price_asks_coingecko_for_nano(monkeypatch):
    urls = []

    def fake_get(url, timeout=15):
        urls.append(url)
        return {"nano": {"usd": 0.9, "usd_24h_change": 1.5,
                         "usd_market_cap": 120_000_000, "usd_24h_vol": 2_000_000}}

    monkeypatch.setattr(trading_fetchers, "_http_get_json", fake_get)
    result = trading_fetchers.fetch_current_price("XNO-USDT")

    assert result["error"] is None
    assert result["price"] == 0.9
    assert len(urls) == 1 and "ids=nano&" in urls[0]


def test_monitor_crypto_xno_asks_coingecko_for_nano(monkeypatch):
    urls = []

    def fake_get_json(url, headers=None):
        urls.append(url)
        return {"name": "Nano", "market_data": {
            "current_price": {"usd": 0.9},
            "price_change_percentage_24h": 1.5,
            "market_cap": {"usd": 120_000_000},
            "total_volume": {"usd": 2_000_000},
        }}

    monkeypatch.setattr(monitor_fetchers, "_get_json", fake_get_json)
    result = monitor_fetchers.fetch("crypto_XNO")

    assert result["error"] is None
    assert urls and urls[0].startswith("https://api.coingecko.com/api/v3/coins/nano?")
