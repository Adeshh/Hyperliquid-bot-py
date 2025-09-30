import asyncio
import math
import os
import signal
import sys
from datetime import datetime, timedelta
from typing import Optional

import pytz
import yaml
from dotenv import load_dotenv
from eth_account import Account
from eth_account.signers.local import LocalAccount

# Hyperliquid SDK imports
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants


IST_TZ = pytz.timezone("Asia/Kolkata")
UTC_TZ = pytz.utc

# Override testnet URL since SDK's is incorrect
TESTNET_URL = "https://api.hyperliquid-testnet.xyz"  # Updated to match your screenshot

# ANSI color codes
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"
RESET = "\033[0m"


class GracefulExit(Exception):
    pass


def install_signal_handlers():
    def _handler(signum, frame):
        raise GracefulExit()

    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGTERM, _handler)


def parse_bool_env(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_float(name: str, default: float) -> float:
    v = os.getenv(name)
    try:
        return float(v) if v is not None and v != "" else default
    except Exception:
        return default


def env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    try:
        return int(v) if v is not None and v != "" else default
    except Exception:
        return default


def load_config_file(path: str = "config.yaml") -> dict:
    try:
        with open(path, "r") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def ist_clock_today(time_str: str) -> datetime:
    now_ist = datetime.now(IST_TZ)
    hour, minute = map(int, time_str.split(":"))
    dt = now_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if dt < now_ist:
        dt = dt + timedelta(days=1)
    return dt


def ist_to_utc(dt_ist: datetime) -> datetime:
    return dt_ist.astimezone(UTC_TZ)


def log_info(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{BLUE}[{now}] INFO: {msg}{RESET}")


def log_price(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{CYAN}[{now}] PRICE: {msg}{RESET}")


def log_order(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{YELLOW}[{now}] ORDER: {msg}{RESET}")


def log_fill(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{GREEN}[{now}] FILL: {msg}{RESET}")


def log_pnl(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{MAGENTA}[{now}] PNL: {msg}{RESET}")


def log_error(msg: str):
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{RED}[{now}] ERROR: {msg}{RESET}")


def log_debug(msg: str):
    # Only print debug logs when HL_DEBUG is truthy
    if os.getenv("HL_DEBUG", "").strip().lower() not in {"1", "true", "yes", "y", "on"}:
        return
    now = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{YELLOW}[{now}] DEBUG: {msg}{RESET}")


class HLClient:
    def __init__(self, account_address: str, secret_key: str, balance_check_address: str = None, use_testnet: bool = False):
        base_url = TESTNET_URL if use_testnet else constants.MAINNET_API_URL
        log_debug(f"Using API URL: {base_url}")
        
        self.info = Info(base_url, skip_ws=True)
        
        # Create LocalAccount wallet from private key
        wallet: LocalAccount = Account.from_key(secret_key)
        if wallet.address.lower() != account_address.lower():
            raise ValueError("Account address does not match private key")
            
        # Initialize Exchange with wallet and base_url
        self.exchange = Exchange(wallet=wallet, base_url=base_url)
        self.wallet_address = wallet.address
        # Address to check balance from (could be different from signing wallet)
        self.balance_check_address = balance_check_address or wallet.address
        log_debug(f"Signing wallet address: {self.wallet_address}")
        log_debug(f"Balance check address: {self.balance_check_address}")
        
        # API call caching to reduce rate limiting
        self._price_cache = {}
        self._position_cache = {}
        self._equity_cache = {}
        self._cache_timestamps = {}
        
        log_info(f"Connected to {'testnet' if use_testnet else 'mainnet'}")

    def _is_cache_valid(self, cache_key: str, max_age_seconds: float = 2.0) -> bool:
        """Check if cached data is still valid"""
        if cache_key not in self._cache_timestamps:
            return False
        age = (datetime.now().timestamp() - self._cache_timestamps[cache_key])
        return age < max_age_seconds

    def clear_cache(self):
        """Clear all cached data"""
        self._price_cache.clear()
        self._position_cache.clear()
        self._equity_cache.clear()
        self._cache_timestamps.clear()
        log_debug("API cache cleared")

    def get_position_szi(self, coin: str, max_age_seconds: float = 2.0) -> float:
        cache_key = f"position_{coin}"
        
        # Return cached data if still valid
        if self._is_cache_valid(cache_key, max_age_seconds):
            return self._position_cache.get(cache_key, 0.0)
            
        try:
            # For API wallet setups, positions may be in the main account (balance_check_address)
            # while trades are executed through the API wallet (wallet_address)
            position_check_address = self.balance_check_address
            log_debug(f"Fetching position for {coin} from position account: {position_check_address}")
            st = self.info.user_state(position_check_address)
            positions = st.get("assetPositions", []) if isinstance(st, dict) else []
            szi = 0.0
            for ap in positions:
                pos = ap.get("position", {}) if isinstance(ap, dict) else {}
                if pos.get("coin") == coin:
                    szi = float(pos.get("szi", 0.0))
                    break
            
            log_debug(f"Position check result: {szi:.6f} {coin} from account {position_check_address}")
            
            # Cache the result
            self._position_cache[cache_key] = szi
            self._cache_timestamps[cache_key] = datetime.now().timestamp()
            return szi
        except Exception:
            return 0.0

    def _format_order(self, coin: str, is_buy: bool, sz: float, limit_px: float, reduce_only: bool = False):
        if coin == "ETH":
            formatted_sz = round_to_eth_precision(sz)
            formatted_px = round_to_eth_tick(limit_px)
        else:
            formatted_sz = float(format_price_size(sz, 6))
            formatted_px = float(format_price_size(limit_px, 2))
        return {
            "coin": coin,
            "is_buy": is_buy,
            "sz": formatted_sz,
            "limit_px": formatted_px,
            "order_type": {"limit": {"tif": "Gtc"}},
            "reduce_only": reduce_only,
        }, formatted_sz, formatted_px

    def is_order_open(self, oid: int) -> bool:
        try:
            if hasattr(self.info, "open_orders"):
                # Check open orders from the MAIN/POSITION account (not API wallet)
                query_address = self.balance_check_address
                oo = self.info.open_orders(query_address)
                if isinstance(oo, list):
                    for o in oo:
                        if (o.get("oid") or o.get("orderId") or o.get("order_id")) == oid:
                            return True
            return False
        except Exception:
            return False

    def place_exit(self, coin: str, is_buy: bool, sz: float, px: float, tpsl: str = "tp") -> Optional[int]:
        # Use trigger orders for exits to avoid reduce-only rejections
        if coin == "ETH":
            fpx = round_to_eth_tick(px)
            fsz = round_to_eth_precision(sz)
        else:
            fpx = float(format_price_size(px, 2))
            fsz = float(format_price_size(sz, 6))
        side = "BUY" if is_buy else "SELL"
        order = {
            "coin": coin,
            "is_buy": is_buy,
            "sz": fsz,
            "limit_px": fpx,  # HL requires limit_px even for trigger orders in request type
            "order_type": {"trigger": {"triggerPx": fpx, "isMarket": False, "tpsl": tpsl}},
            "reduce_only": True,
        }
        log_order(f"Placing {tpsl.upper()} trigger {side}: {fsz} {coin} @ {fpx}")
        try:
            resp = self.exchange.bulk_orders([order]) if hasattr(self.exchange, "bulk_orders") else self.exchange.order(order)
            log_order(f"Exit response: {resp}")
            if isinstance(resp, dict) and resp.get("status") == "ok":
                data = resp.get("response", {}).get("data", {})
                statuses = data.get("statuses", [])
                if statuses and isinstance(statuses[0], dict):
                    if "resting" in statuses[0]:
                        return statuses[0]["resting"]["oid"]
        except Exception as e:
            log_error(f"Exit order failed: {e}")
        return None

    def get_mark_price(self, asset: str, max_age_seconds: float = 1.0) -> float:
        cache_key = f"price_{asset}"
        
        # Return cached data if still valid
        if self._is_cache_valid(cache_key, max_age_seconds):
            return self._price_cache.get(cache_key, 0.0)
            
        try:
            # Get L2 snapshot
            l2_data = self.info.l2_snapshot(asset)
            if not l2_data or "levels" not in l2_data:
                log_error(f"No L2 data for {asset}")
                return 0.0
                
            # Get best bid/ask from levels
            levels = l2_data["levels"]
            if len(levels) < 2:
                log_error(f"Incomplete L2 data for {asset}: {levels}")
                return 0.0
                
            # Best bid is first entry in levels[0]
            # Best ask is first entry in levels[1]
            bid = float(levels[0][0]["px"]) if levels[0] else 0.0
            ask = float(levels[1][0]["px"]) if levels[1] else 0.0
            
            price = 0.0
            if bid and ask:
                # Use mid price
                price = (bid + ask) / 2.0
            elif bid:
                price = bid
            elif ask:
                price = ask
            else:
                log_error(f"No bid/ask prices in L2 data for {asset}")
                return 0.0
            
            # Cache the result
            self._price_cache[cache_key] = price
            self._cache_timestamps[cache_key] = datetime.now().timestamp()
            return price
        except Exception as e:
            log_error(f"Error fetching mark price: {e}")
            return 0.0

    def get_equity_usd(self, address: str, max_age_seconds: float = 5.0) -> float:
        cache_key = f"equity_{address}"
        
        # Return cached data if still valid
        if self._is_cache_valid(cache_key, max_age_seconds):
            return self._equity_cache.get(cache_key, 0.0)
            
        try:
            # Use the balance check address (could be main account, not API wallet)
            st = self.info.user_state(self.balance_check_address)
            log_debug(f"User state response for {self.balance_check_address}: {st}")
            
            equity = 0.0
            if isinstance(st, dict):
                if "equity" in st:
                    equity = float(st["equity"])
                    log_debug(f"Found equity: ${equity}")
                elif "marginSummary" in st and "accountValue" in st["marginSummary"]:
                    equity = float(st["marginSummary"]["accountValue"])
                    log_debug(f"Found account value (marginSummary): ${equity}")
                elif "crossMarginSummary" in st and "accountValue" in st["crossMarginSummary"]:
                    equity = float(st["crossMarginSummary"]["accountValue"])
                    log_debug(f"Found account value (crossMarginSummary): ${equity}")
                else:
                    log_error(f"No equity found in user state: {st}")
                    return 0.0
            
            # Cache the result
            self._equity_cache[cache_key] = equity
            self._cache_timestamps[cache_key] = datetime.now().timestamp()
            return equity
        except Exception as e:
            log_error(f"Error fetching equity: {e}")
            return 0.0

    def place_limit(self, coin: str, is_buy: bool, sz: float, limit_px: float, reduce_only: bool = False):
        # Build formatted order and validate notional
        order, formatted_sz, formatted_px = self._format_order(coin, is_buy, sz, limit_px, reduce_only)
        if not validate_order_value(formatted_px, formatted_sz, 10.0):
            notional = formatted_px * formatted_sz
            log_error(f"Order value ${notional:.2f} below $10 minimum requirement")
            return None
        side = "BUY" if is_buy else "SELL"
        log_order(f"Placing {side} order: {formatted_sz} {coin} @ {formatted_px} USD (notional: ${(formatted_px * formatted_sz):.2f})")
        log_debug(f"Order payload: {order}")
        
        # Prefer dict-based bulk_orders API (stable across SDK versions)
        if hasattr(self.exchange, "bulk_orders"):
            return self.exchange.bulk_orders([order])
        # Fallback: try dict-based single order
        try:
            return self.exchange.order(order)
        except TypeError:
            # Fallback to positional signature if dict form unsupported
            try:
                return self.exchange.order(coin, is_buy, formatted_sz, formatted_px, {"limit": {"tif": "Gtc"}}, reduce_only)
            except Exception as e:
                log_error(f"Order placement failed: {e}")
                raise

    def cancel_all(self):
        try:
            log_info(f"Cancelling all open orders for main account {self.balance_check_address} using API wallet {self.wallet_address}...")
            # Always drive cancellation by enumerating open orders on the MAIN account,
            # then cancelling each by oid via the API wallet (which is authorized).
            if hasattr(self.info, "open_orders") and hasattr(self.exchange, "cancel"):
                try:
                    oo = self.info.open_orders(self.balance_check_address)
                    log_debug(f"Open orders (main account): {oo}")
                    if isinstance(oo, list):
                        for o in oo:
                            coin = o.get("coin") or o.get("asset")
                            is_buy = o.get("isBuy") if "isBuy" in o else o.get("is_buy")
                            oid = o.get("oid") or o.get("orderId") or o.get("order_id")
                            if coin is not None and is_buy is not None and oid is not None:
                                try:
                                    self.exchange.cancel(coin, bool(is_buy), oid)
                                except Exception as ce:
                                    log_debug(f"Cancel failed for {coin} oid={oid}: {ce}")
                        return True
                except Exception as e:
                    log_debug(f"Cancel-by-list failed: {e}")
            # If we couldn't enumerate or cancel individually, attempt generic cancel_all as a last resort
            # (some SDKs may scope this to the linked main account automatically).
            if hasattr(self.exchange, "cancel_all"):
                try:
                    return self.exchange.cancel_all()
                except Exception as e:
                    log_debug(f"Generic cancel_all failed: {e}")
            if hasattr(self.exchange, "bulk_cancel"):
                try:
                    return self.exchange.bulk_cancel()
                except Exception as e:
                    log_debug(f"bulk_cancel failed: {e}")
            log_error("Unable to cancel open orders - no working cancellation method")
            return None
        except Exception as e:
            log_error(f"Error cancelling orders: {e}")
            return None


async def wait_until(ts_utc: datetime):
    while datetime.now(UTC_TZ) < ts_utc:
        await asyncio.sleep(0.5)


def compute_position_size_usd(position_value_usd: float) -> float:
    """Calculate position size using fixed USD value"""
    size = max(0.0, position_value_usd)
    log_debug(f"Using fixed position value: ${size}")
    return size


def compute_qty_from_usd(notional_usd: float, price: float, leverage: int) -> float:
    if price <= 0 or leverage <= 0:
        return 0.0
    qty = (notional_usd * leverage) / price
    log_debug(f"Computing quantity: ${notional_usd} * {leverage}x / ${price} = {qty}")
    return qty


def round_qty(sz: float, step: float = 1e-6) -> float:
    rounded = math.floor(sz / step) * step
    log_debug(f"Rounding {sz} to {rounded} (step={step})")
    return rounded

def round_to_eth_precision(sz: float) -> float:
    """Round size to ETH precision (4 decimal places as per szDecimals)"""
    rounded = round(sz, 4)  # ETH has szDecimals: 4
    log_debug(f"Rounding ETH size {sz} to {rounded} (4 decimals)")
    return rounded

def round_to_eth_tick(price: float) -> float:
    """Round price to ETH tick size (0.1 for ETH futures)"""
    # ETH futures use 0.1 tick size
    tick_size = 0.1
    rounded = round(price / tick_size) * tick_size
    log_debug(f"Rounding ETH price {price} to {rounded} (tick: {tick_size})")
    return rounded

def format_price_size(value: float, decimals: int = 6) -> str:
    """Format price/size to avoid trailing zeros (Hyperliquid requirement)"""
    # Round to specified decimals, then remove trailing zeros
    formatted = f"{value:.{decimals}f}".rstrip('0').rstrip('.')
    return formatted

def validate_order_value(price: float, size: float, min_value: float = 10.0) -> bool:
    """Validate that order meets minimum notional value requirement"""
    notional = price * size
    return notional >= min_value


def compute_trade_loss_usd(is_long: bool, entry_px: float, sl_px: float, qty: float) -> float:
    """Compute loss in USD for a position that exited at stop-loss."""
    if qty <= 0 or entry_px <= 0 or sl_px <= 0:
        return 0.0
    if is_long:
        pnl = (sl_px - entry_px) * qty
    else:
        pnl = (entry_px - sl_px) * qty
    return abs(pnl) if pnl < 0 else 0.0


async def place_with_repricing(client: HLClient, coin: str, is_buy: bool, sz: float, px: float, reprice_interval_sec: int, reprice_step_percent: float):
    price = px
    side = "BUY" if is_buy else "SELL"
    # Place initial order
    resp = client.place_limit(coin, is_buy, sz, price, reduce_only=False)
    if not (isinstance(resp, dict) and resp.get("status") == "ok"):
        log_error(f"{side} order failed to place: {resp}")
        return None
    data = resp.get("response", {}).get("data", {})
    statuses = data.get("statuses", [])
    if not statuses or not isinstance(statuses[0], dict):
        log_error(f"{side} order unexpected response: {resp}")
        return None

    # If filled immediately, return
    if "resting" not in statuses[0]:
        log_order(f"✅ {side} order filled immediately")
        return resp

    oid = statuses[0]["resting"]["oid"]
    log_order(f"✅ {side} order resting (oid={oid})")

    # Reprice loop: modify the SAME oid every interval until it disappears (filled) or max cycles
    max_cycles = 60  # 2 minutes at 2s default
    for i in range(max_cycles):
        # Safety check: if price becomes invalid, stop repricing
        if price <= 0:
            log_error(f"Invalid price {price} during repricing, stopping")
            return None
            
        # Check if order filled before waiting
        if not client.is_order_open(oid):
            # Use cached position data to avoid extra API call
            pos_szi = client.get_position_szi(coin, max_age_seconds=5.0)
            log_debug(f"oid={oid} no longer open; current position szi={pos_szi}")
            log_fill(f"Order oid={oid} filled")
            return {"filled": True, "oid": oid}
            
        # Wait for reprice interval
        log_debug(f"Waiting {reprice_interval_sec}s before repricing oid={oid}")
        await asyncio.sleep(reprice_interval_sec)
        
        # Check again after waiting (order might have filled during sleep)
        if not client.is_order_open(oid):
            # Use cached position data to avoid extra API call
            pos_szi = client.get_position_szi(coin, max_age_seconds=5.0)
            log_debug(f"oid={oid} no longer open; current position szi={pos_szi}")
            log_fill(f"Order oid={oid} filled")
            return {"filled": True, "oid": oid}
        # compute new price
        step = reprice_step_percent / 100.0
        new_price = price * (1.0 + step) if is_buy else price * (1.0 - step)
        # round to tick
        new_price = round_to_eth_tick(new_price) if coin == "ETH" else float(format_price_size(new_price, 2))
        try:
            # Try to modify the existing order first (preferred method)
            if hasattr(client.exchange, "modify_order"):
                try:
                    client.exchange.modify_order(
                        oid=oid,
                        name=coin,
                        is_buy=is_buy,
                        sz=sz,
                        limit_px=new_price,
                        order_type={"limit": {"tif": "Gtc"}},
                        reduce_only=False,
                    )
                    log_order(f"Modified order oid={oid}: ${price:.2f} -> ${new_price:.2f}")
                    price = new_price
                except Exception as me:
                    log_error(f"Modify failed for oid={oid}: {me}")
                    # Check if order filled during modify attempt
                    if not client.is_order_open(oid):
                        log_fill(f"Order oid={oid} filled during modify attempt")
                        return {"filled": True, "oid": oid}
                    # Fallback to cancel+replace if modify fails
                    log_debug("Falling back to cancel+replace method")
                    if hasattr(client.exchange, "cancel"):
                        try:
                            client.exchange.cancel(coin, is_buy, oid)
                            log_debug(f"Cancelled order oid={oid} for repricing fallback")
                        except Exception as ce:
                            log_error(f"Cancel fallback failed for oid={oid}: {ce}")
                            return None
                        
                        # Small delay to ensure cancel is processed
                        await asyncio.sleep(0.1)
                        
                        # Place replacement order
                        resp2 = client.place_limit(coin, is_buy, sz, new_price, reduce_only=False)
                        if not (isinstance(resp2, dict) and resp2.get("status") == "ok"):
                            log_error(f"Reprice replace failed: {resp2}")
                            return None
                        data2 = resp2.get("response", {}).get("data", {})
                        statuses2 = data2.get("statuses", [])
                        if not statuses2 or not isinstance(statuses2[0], dict):
                            log_error(f"Unexpected response structure: {resp2}")
                            return None
                            
                        if "resting" not in statuses2[0]:
                            # If immediately filled, treat as success
                            log_fill("Replacement order filled immediately during repricing")
                            return {"filled": True, "oid": oid}
                            
                        oid = statuses2[0]["resting"]["oid"]
                        log_order(f"Repriced (cancel+replace fallback) new oid={oid}: ${price:.2f} -> ${new_price:.2f}")
                        price = new_price
                    else:
                        log_error("No cancel method available for fallback")
                        return None
            else:
                # Fallback to cancel+replace if modify_order not available
                log_debug("modify_order not available, using cancel+replace")
                if hasattr(client.exchange, "cancel"):
                    try:
                        client.exchange.cancel(coin, is_buy, oid)
                        log_debug(f"Cancelled order oid={oid} for repricing")
                    except Exception as ce:
                        log_error(f"Cancel failed for oid={oid}: {ce}")
                        # If cancel failed but order vanished, treat as filled
                        if not client.is_order_open(oid):
                            log_fill(f"Order oid={oid} filled during cancel attempt")
                            return {"filled": True, "oid": oid}
                        return None
                else:
                    log_error("No cancel method available for repricing")
                    return None
                    
                # Small delay to ensure cancel is processed
                await asyncio.sleep(0.1)
                
                # Place replacement order
                resp2 = client.place_limit(coin, is_buy, sz, new_price, reduce_only=False)
                if not (isinstance(resp2, dict) and resp2.get("status") == "ok"):
                    log_error(f"Reprice replace failed: {resp2}")
                    return None
                data2 = resp2.get("response", {}).get("data", {})
                statuses2 = data2.get("statuses", [])
                if not statuses2 or not isinstance(statuses2[0], dict):
                    log_error(f"Unexpected response structure: {resp2}")
                    return None
                    
                if "resting" not in statuses2[0]:
                    # If immediately filled, treat as success
                    log_fill("Replacement order filled immediately during repricing")
                    return {"filled": True, "oid": oid}
                    
                oid = statuses2[0]["resting"]["oid"]
                log_order(f"Repriced (cancel+replace) new oid={oid}: ${price:.2f} -> ${new_price:.2f}")
                price = new_price
        except Exception as e:
            log_error(f"Reprice step failed for oid={oid}: {e}")
            # Check if filled in the meantime
            if not client.is_order_open(oid):
                log_fill(f"Order oid={oid} filled during reprice step")
                return {"filled": True, "oid": oid}
            return None
    log_error(f"Repricing timed out for oid={oid}")
    return None

async def place_exits_and_wait(client: HLClient, coin: str, position_is_long: bool, qty: float, entry_px: float, sl_px: float, tp_px: float, poll_interval: float = 1.5, settle_wait_sec: float = 2.0):
    # Avoid reliance on immediate position reflection; use the intended side to place exits now
    actual_side = "long" if position_is_long else "short"

    # Build exits according to intended position side
    if actual_side == "long":
        tp_oid = client.place_exit(coin, False, qty, tp_px, tpsl="tp")  # sell tp
        sl_oid = client.place_exit(coin, False, qty, sl_px, tpsl="sl")  # sell sl
    else:
        tp_oid = client.place_exit(coin, True, qty, tp_px, tpsl="tp")   # buy tp
        sl_oid = client.place_exit(coin, True, qty, sl_px, tpsl="sl")   # buy sl
    log_debug(f"Exit oids -> TP: {tp_oid}, SL: {sl_oid}")
    
    # Wait for position to settle in main account after API wallet trade
    await asyncio.sleep(settle_wait_sec)
    
    # Verify we still have the position after placing exits (with retries)
    for attempt in range(3):
        post_exit_szi = client.get_position_szi(coin, max_age_seconds=0.0)
        log_debug(f"Position verification attempt {attempt + 1}/3: {post_exit_szi:.6f} {coin}")
        if abs(post_exit_szi) > 0:
            log_debug(f"Position confirmed after exits: {post_exit_szi:.6f} {coin}")
            break
        if attempt < 2:  # Don't sleep after last attempt
            await asyncio.sleep(1.0)
    else:
        log_error("Position not found after placing exits - may indicate account setup issue")
        return "ambiguous", 0.0

    # If exits rejected (e.g., reduce-only would increase), retry a few times with fresh side read
    retries = 3
    while (tp_oid is None or sl_oid is None) and retries > 0:
        await asyncio.sleep(poll_interval)
        szi = client.get_position_szi(coin)
        side_now = "long" if szi > 0 else ("short" if szi < 0 else None)
        if side_now is None:
            log_error("Position vanished while placing exits; treating as SL/flat")
            return "sl", 0.0
        if tp_oid is None:
            tp_oid = client.place_exit(coin, False if side_now == "long" else True, qty, tp_px, tpsl="tp")
        if sl_oid is None:
            sl_oid = client.place_exit(coin, False if side_now == "long" else True, qty, sl_px, tpsl="sl")
        retries -= 1
    
    # If we still can't place both exits after retries, log error and continue with what we have
    if tp_oid is None and sl_oid is None:
        log_error("Failed to place both TP and SL orders after retries; position may be at risk")
        return "ambiguous", 0.0
    elif tp_oid is None:
        log_error("Failed to place TP order; only SL active")
    elif sl_oid is None:
        log_error("Failed to place SL order; only TP active")
    
    # Poll until one fills - ONLY check order status, ignore position reads for exit detection
    while True:
        await asyncio.sleep(poll_interval)
        
        # Check exit order status - this is the ONLY reliable way to detect exits
        tp_open = tp_oid is not None and client.is_order_open(tp_oid)
        sl_open = sl_oid is not None and client.is_order_open(sl_oid)
        
        log_debug(f"Exit order status check: TP open={tp_open}, SL open={sl_open}")

        # If one exit closed, that exit triggered - cancel the other
        if tp_open and not sl_open:
            # SL triggered (SL order no longer open)
            log_order("SL order closed - SL triggered, cancelling TP order")
            client.cancel_order(coin, False if actual_side == "long" else True, tp_oid)
            loss = compute_trade_loss_usd(actual_side == "long", entry_px, sl_px, qty)
            return "sl", loss
            
        if sl_open and not tp_open:
            # TP triggered (TP order no longer open)
            log_order("TP order closed - TP triggered, cancelling SL order")
            client.cancel_order(coin, False if actual_side == "long" else True, sl_oid)
            return "tp", 0.0

        # If both orders still open, position is still active - continue waiting
        if tp_open and sl_open:
            # Verify position still exists (should be non-zero)
            szi = client.get_position_szi(coin, max_age_seconds=0.5)
            if abs(szi) == 0:
                log_error(f"Both exits open but position reads flat ({szi:.6f}) - possible exchange lag")
                # Wait longer before checking again
                await asyncio.sleep(3.0)
            else:
                log_debug(f"Position still active: {szi:.4f} {coin}, both exits monitoring")
            continue

        # If both orders closed (both vanished), this shouldn't happen
        if not tp_open and not sl_open:
            log_error("Both TP and SL orders disappeared - treating as ambiguous")
            return "ambiguous", 0.0


async def run_bot():
    load_dotenv()

    cfg = load_config_file("config.yaml")

    # Required credentials (env-only per your request)
    account_address = os.getenv("HL_ACCOUNT_ADDRESS", "").strip()
    secret_key = os.getenv("HL_SECRET_KEY", "").strip()
    # Optional: separate main account for balance checking (if using API wallet)
    main_account_address = os.getenv("HL_MAIN_ACCOUNT_ADDRESS", "").strip()
    if not account_address or not secret_key:
        log_error("Missing HL_ACCOUNT_ADDRESS or HL_SECRET_KEY in .env")
        return
    
    # Use main account address for balance checking if provided, otherwise use API wallet address
    balance_check_address = main_account_address if main_account_address else account_address
    log_info(f"Using API wallet for trading: {account_address}")
    if main_account_address:
        log_info(f"Using main account for positions/balance: {main_account_address}")
        log_info(f"SETUP: API wallet ({account_address}) trades on behalf of main account ({main_account_address})")
    else:
        log_info(f"Using same wallet for trading and positions: {account_address}")
        log_info(f"SETUP: Single wallet setup - all operations on {account_address}")

    # Session and toggles: .env first, fallback to config.yaml
    start_time_ist = os.getenv("HL_START_TIME_IST") or cfg.get("session", {}).get("start_time_ist", "19:00")
    stop_time_ist = os.getenv("HL_STOP_TIME_IST") or cfg.get("session", {}).get("stop_time_ist", "23:00")
    instrument = os.getenv("HL_INSTRUMENT") or cfg.get("session", {}).get("instrument", "BTC")
    use_testnet = parse_bool_env(os.getenv("HL_TESTNET"), bool(cfg.get("session", {}).get("testnet", False)))

    # Risk and sizing
    leverage = env_int("HL_LEVERAGE", int(cfg.get("risk", {}).get("leverage", 10)))
    max_loss_usd = env_float("HL_MAX_LOSS_USD", float(cfg.get("risk", {}).get("max_loss_usd", 100.0)))
    position_value_usd = env_float("HL_POSITION_VALUE_USD", float(cfg.get("risk", {}).get("position_value_usd", 50.0)))

    # Strategy
    buffer_percent = env_float("HL_BUFFER_PERCENT", float(cfg.get("strategy", {}).get("buffer_percent", 3.0)))
    stop_loss_percent = env_float("HL_STOP_LOSS_PERCENT", float(cfg.get("strategy", {}).get("stop_loss_percent", 1.0)))
    take_profit_percent = env_float("HL_TAKE_PROFIT_PERCENT", float(cfg.get("strategy", {}).get("take_profit_percent", 2.0)))

    # Execution
    reprice_interval_sec = env_int("HL_REPRICE_INTERVAL_SEC", int(cfg.get("execution", {}).get("reprice_interval_sec", 2)))
    reprice_step_percent = env_float("HL_REPRICE_STEP_PERCENT", float(cfg.get("execution", {}).get("reprice_step_percent", 0.05)))
    # Position settlement wait after entry before verifying exits (to account for API->main account reflection)
    settle_wait_sec = env_float("HL_SETTLE_WAIT_SEC", float(cfg.get("execution", {}).get("settle_wait_sec", 2.0)))

    # Log config
    log_info(f"Trading {instrument} with {leverage}x leverage")
    log_info(f"Position value: ${position_value_usd} USD")
    log_info(f"Buffer: {buffer_percent}%, SL: {stop_loss_percent}%, TP: {take_profit_percent}%")
    log_info(f"Max loss: ${max_loss_usd}")
    log_info(f"Reprice every {reprice_interval_sec}s by {reprice_step_percent}%")

    install_signal_handlers()

    start_ist = ist_clock_today(start_time_ist)
    stop_ist = ist_clock_today(stop_time_ist)
    if stop_ist <= start_ist:
        stop_ist = stop_ist + timedelta(days=1)

    start_utc = ist_to_utc(start_ist)
    stop_utc = ist_to_utc(stop_ist)

    client = HLClient(account_address, secret_key, balance_check_address, use_testnet=use_testnet)

    log_info(f"Waiting until start time IST {start_ist.strftime('%Y-%m-%d %H:%M:%S')} ...")
    await wait_until(start_utc)

    # Capture P once for session
    P = client.get_mark_price(instrument)
    if P <= 0:
        log_error("Failed to fetch initial price P.")
        return
    buy_trigger = P * (1.0 + buffer_percent / 100.0)
    sell_trigger = P * (1.0 - buffer_percent / 100.0)



    realized_pnl_usd = 0.0

    in_position = False
    position_is_long: Optional[bool] = None
    entry_price: Optional[float] = None
    qty: float = 0.0
    entry_order_placed = False  # Track if we've placed an entry order

    # Log session parameters once
    log_info("═" * 60)
    log_info("SESSION PARAMETERS:")
    log_info(f"  Reference Price (P): ${P:.2f}")
    log_info(f"  Buy Trigger:         ${buy_trigger:.2f} (P + {buffer_percent}%)")
    log_info(f"  Sell Trigger:        ${sell_trigger:.2f} (P - {buffer_percent}%)")
    log_info(f"  Stop Loss:           {stop_loss_percent}% from entry")
    log_info(f"  Take Profit:         {take_profit_percent}% from entry")
    log_info("═" * 60)
    log_info("Waiting for trigger price to be reached...")

    # Ensure we start clean: no stray open orders
    client.cancel_all()

    try:
        while datetime.now(UTC_TZ) < stop_utc:
            if realized_pnl_usd <= -max_loss_usd:
                log_error("Max loss limit reached. Stopping.")
                break

            px = client.get_mark_price(instrument, max_age_seconds=2.0)
            
            # Source-of-truth guard: sync in_position with exchange each loop (cached)
            szi_now = client.get_position_szi(instrument, max_age_seconds=1.5)
            if abs(szi_now) > 0:
                if not in_position:
                    in_position = True
                    position_is_long = True if szi_now > 0 else False
                    entry_order_placed = True  # Block new entries when position exists
                    log_info(f"Detected existing live position on exchange: {'LONG' if position_is_long else 'SHORT'} size={abs(szi_now)}")
            else:
                # Position is flat on exchange, reset local state
                if in_position:
                    log_info("Position closed on exchange, resetting local state")
                    in_position = False
                    position_is_long = None
                    entry_price = None
                    entry_order_placed = False

            if not in_position and not entry_order_placed:
                if px >= buy_trigger:
                    # Clear any stray resting entry orders before entering
                    client.cancel_all()
                    client.clear_cache()  # Clear cache to get fresh data
                    entry_order_placed = True  # Mark that we're placing an entry order
                    log_price(f"🔥 BUY TRIGGER HIT! Price: ${px:.2f} >= ${buy_trigger:.2f}")
                    notional = compute_position_size_usd(position_value_usd)
                    raw_qty = compute_qty_from_usd(notional, px, leverage)
                    qty = round_to_eth_precision(raw_qty) if instrument == "ETH" else round_qty(raw_qty)
                    if qty <= 0:
                        log_error("Position size is zero; check .env/config position_value_usd.")
                        entry_order_placed = False  # Reset flag on error
                        return
                    
                    # Calculate position targets
                    sl_price = px * (1.0 - stop_loss_percent / 100.0)
                    tp_price = px * (1.0 + take_profit_percent / 100.0)
                    
                    log_order(f"📈 ENTERING LONG POSITION:")
                    log_order(f"  Entry Price:    ${px:.2f}")
                    log_order(f"  Quantity:       {qty} {instrument}")
                    log_order(f"  Stop Loss:      ${sl_price:.2f}")
                    log_order(f"  Take Profit:    ${tp_price:.2f}")
                    
                    # ENTRY MUTEX: prevent concurrent entries while repricing
                    entry_order_placed = True
                    order_result = await place_with_repricing(client, instrument, True, qty, px, reprice_interval_sec, reprice_step_percent)
                    if order_result is not None:
                        in_position = True
                        position_is_long = True
                        entry_price = px
                        log_fill(f"✅ LONG POSITION ENTERED: {qty} {instrument} @ ${px:.2f}")
                        # Place exits and wait for result
                        outcome, loss_usd = await place_exits_and_wait(client, instrument, True, qty, entry_price, sl_price, tp_price, settle_wait_sec=settle_wait_sec)
                        if outcome == "tp":
                            log_info("🏆 TARGET REACHED - BOT STOPPING COMPLETELY!")
                            return
                        else:
                            # SL hit or ambiguous; rearm triggers
                            realized_pnl_usd -= loss_usd
                            log_pnl(f"Cumulative loss: ${-realized_pnl_usd:.2f} / max ${max_loss_usd:.2f}")
                            if -realized_pnl_usd >= max_loss_usd:
                                log_error("Max cumulative loss reached. Stopping.")
                                return
                            log_info("Stop loss/ambiguous exit detected, cooling down before rearming triggers...")
                            # Add cooldown to prevent immediate re-entry
                            await asyncio.sleep(5.0)
                            
                            # CRITICAL: Verify position is actually flat before allowing re-entry
                            # Wait a bit longer and check multiple times to be absolutely sure
                            await asyncio.sleep(2.0)
                            
                            # Check position multiple times with fresh reads
                            position_checks = []
                            for check_num in range(3):
                                await asyncio.sleep(1.0)  # 1 second between checks
                                fresh_szi = client.get_position_szi(instrument, max_age_seconds=0.0)
                                position_checks.append(fresh_szi)
                                log_debug(f"Position verification check {check_num + 1}/3: {fresh_szi:.6f} {instrument}")
                            
                            # All checks must be zero to allow re-entry
                            if any(abs(szi) > 0 for szi in position_checks):
                                non_zero_checks = [szi for szi in position_checks if abs(szi) > 0]
                                log_error(f"Position still exists after exit (checks: {non_zero_checks}), staying in position mode")
                                # Don't reset flags - keep in position mode
                                continue
                            else:
                                log_info(f"Position confirmed flat after {len(position_checks)} checks, allowing re-entry")
                                in_position = False
                                position_is_long = None
                                entry_price = None
                                entry_order_placed = False  # Reset flag to allow new entries
                    else:
                        log_error("Failed to enter LONG position - order placement failed")
                        entry_order_placed = False  # Reset flag on failure
                        continue
                    
                elif px <= sell_trigger:
                    # Clear any stray resting entry orders before entering
                    client.cancel_all()
                    client.clear_cache()  # Clear cache to get fresh data
                    entry_order_placed = True  # Mark that we're placing an entry order
                    log_price(f"🔥 SELL TRIGGER HIT! Price: ${px:.2f} <= ${sell_trigger:.2f}")
                    notional = compute_position_size_usd(position_value_usd)
                    raw_qty = compute_qty_from_usd(notional, px, leverage)
                    qty = round_to_eth_precision(raw_qty) if instrument == "ETH" else round_qty(raw_qty)
                    if qty <= 0:
                        log_error("Position size is zero; check .env/config position_value_usd.")
                        entry_order_placed = False  # Reset flag on error
                        return
                    
                    # Calculate position targets
                    sl_price = px * (1.0 + stop_loss_percent / 100.0)
                    tp_price = px * (1.0 - take_profit_percent / 100.0)
                    
                    log_order(f"📉 ENTERING SHORT POSITION:")
                    log_order(f"  Entry Price:    ${px:.2f}")
                    log_order(f"  Quantity:       {qty} {instrument}")
                    log_order(f"  Stop Loss:      ${sl_price:.2f}")
                    log_order(f"  Take Profit:    ${tp_price:.2f}")
                    
                    # ENTRY MUTEX: prevent concurrent entries while repricing
                    entry_order_placed = True
                    order_result = await place_with_repricing(client, instrument, False, qty, px, reprice_interval_sec, reprice_step_percent)
                    if order_result is not None:
                        in_position = True
                        position_is_long = False
                        entry_price = px
                        log_fill(f"✅ SHORT POSITION ENTERED: {qty} {instrument} @ ${px:.2f}")
                        # Place exits and wait for result
                        outcome, loss_usd = await place_exits_and_wait(client, instrument, False, qty, entry_price, sl_price, tp_price, settle_wait_sec=settle_wait_sec)
                        if outcome == "tp":
                            log_info("🏆 TARGET REACHED - BOT STOPPING COMPLETELY!")
                            return
                        else:
                            # SL hit or ambiguous; rearm triggers
                            realized_pnl_usd -= loss_usd
                            log_pnl(f"Cumulative loss: ${-realized_pnl_usd:.2f} / max ${max_loss_usd:.2f}")
                            if -realized_pnl_usd >= max_loss_usd:
                                log_error("Max cumulative loss reached. Stopping.")
                                return
                            log_info("Stop loss/ambiguous exit detected, cooling down before rearming triggers...")
                            # Add cooldown to prevent immediate re-entry
                            await asyncio.sleep(5.0)
                            
                            # CRITICAL: Verify position is actually flat before allowing re-entry
                            # Wait a bit longer and check multiple times to be absolutely sure
                            await asyncio.sleep(2.0)
                            
                            # Check position multiple times with fresh reads
                            position_checks = []
                            for check_num in range(3):
                                await asyncio.sleep(1.0)  # 1 second between checks
                                fresh_szi = client.get_position_szi(instrument, max_age_seconds=0.0)
                                position_checks.append(fresh_szi)
                                log_debug(f"Position verification check {check_num + 1}/3: {fresh_szi:.6f} {instrument}")
                            
                            # All checks must be zero to allow re-entry
                            if any(abs(szi) > 0 for szi in position_checks):
                                non_zero_checks = [szi for szi in position_checks if abs(szi) > 0]
                                log_error(f"Position still exists after exit (checks: {non_zero_checks}), staying in position mode")
                                # Don't reset flags - keep in position mode
                                continue
                            else:
                                log_info(f"Position confirmed flat after {len(position_checks)} checks, allowing re-entry")
                                in_position = False
                                position_is_long = None
                                entry_price = None
                                entry_order_placed = False  # Reset flag to allow new entries
                    else:
                        log_error("Failed to enter SHORT position - order placement failed")
                        entry_order_placed = False  # Reset flag on failure
                        continue
            else:
                # No mid-loop TP/SL handling here; exits are managed by place_exits_and_wait
                await asyncio.sleep(1.0)

            await asyncio.sleep(2.0)  # Check every 2 seconds to reduce API calls
    except GracefulExit:
        log_info("Received shutdown signal. Cancelling open orders and exiting...")
    finally:
        client.cancel_all()
        log_info("Bot stopped.")


if __name__ == "__main__":
    asyncio.run(run_bot())