"""Deterministic pump.fun paper-trading bot (agent-fun/replay/v2).

Strategy, in one paragraph: most fresh pump.fun coins die within minutes, so
this bot never buys a launch blind. It watches every coin's trade stream and
only buys after strangers have already proven demand: a bonding curve that
has pulled in several SOL of real reserves, dozens of trades from many
distinct buyers, buy flow still dominating sell flow in the last few
minutes, price still near its peak (momentum alive, not a corpse bounce),
and the creator has not sold. Position size is the harness cap (1% of real
reserves) up to a fixed ceiling, and winners get pyramided once or twice
while momentum holds, because the cap keeps a first entry small. Exits are
mechanical: a hard stop, a trailing stop once a trade is meaningfully in
profit, a take-profit on a moonshot, a creator-sell eject, and time/staleness
exits so the five position slots keep recycling into fresh candidates (the
guardrail needs round trips on at least 20 distinct coins). If the pace of
distinct coins falls behind what a six-hour window needs, the entry filters
loosen in tiers rather than finishing under the guardrail. No clock, no
randomness, no network: decisions depend only on the event stream.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters (strict tier) ---
MIN_REAL_RESERVE = 6 * SOL          # real SOL in the curve: proven demand
MAX_REAL_RESERVE = 45 * SOL         # past this the easy multiple is gone
MIN_AGE_SLOTS = 25                  # let the first sniper burst settle
MAX_AGE_SLOTS = 4200                # ~28 min; older coins rarely revive
MIN_TRADES = 25
MIN_BUYERS = 16
MIN_BUY_SHARE = 0.70                # recent buy volume share
RECENT_SLOTS = 450                  # ~3 min flow window
MOMENTUM_LOOKBACK = 180             # price must be up over ~72 seconds
MIN_MOMENTUM = 1.03
MAX_DRAWDOWN_FROM_PEAK = 0.16       # price within 16% of its peak
MAX_STALE_SLOTS = 150               # a trade must be this fresh

# --- sizing ---
STAKE_CEILING = 600_000_000         # 0.60 SOL first entry ceiling
ADD_CEILING = 450_000_000           # pyramid add ceiling
MIN_STAKE = 20_000_000              # 0.02 SOL; guardrail round trip is 0.01
MAX_ADDS = 2
ADD_MIN_GAIN = 1.06                 # only pyramid a confirmed winner
ADD_MIN_GAP_SLOTS = 250

# --- exits ---
STOP_RATIO = 0.85                   # value/cost hard stop
TRAIL_ARM_RATIO = 1.15              # trailing stop arms here
TRAIL_GIVEBACK = 0.88               # sell if value falls to 88% of peak value
TAKE_PROFIT_RATIO = 1.25
TIME_EXIT_SLOTS = 1600              # ~11 min and not working: recycle slot
TIME_EXIT_MAX_RATIO = 1.10
HARD_TIME_EXIT_SLOTS = 3600        # ~24 min regardless
STALE_EXIT_SLOTS = 1500             # no trades and underwater: leave

BUY_SLIPPAGE_BPS = 300
SELL_SLIPPAGE_BPS = 800


class Coin:
    __slots__ = (
        "created_slot", "first_price", "peak_price", "last_price",
        "trades", "buys", "sells", "buyers", "creator", "creator_sold",
        "last_trade_slot", "flow", "snaps", "real_reserve",
    )

    def __init__(self, slot):
        self.created_slot = slot
        self.first_price = 0.0
        self.peak_price = 0.0
        self.last_price = 0.0
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.buyers = set()
        self.creator = None
        self.creator_sold = False
        self.last_trade_slot = slot
        self.flow = deque()         # (slot, is_buy, quote_lamports)
        self.snaps = deque()        # (slot, price)
        self.real_reserve = 0


class Position:
    __slots__ = ("entry_slot", "peak_ratio", "adds", "last_add_slot",
                 "buy_pending", "sell_pending")

    def __init__(self, slot):
        self.entry_slot = slot
        self.peak_ratio = 1.0
        self.adds = 0
        self.last_add_slot = slot
        self.buy_pending = True
        self.sell_pending = False


coins = {}
positions = {}      # mint -> Position (ours, incl. pending buys)
bought_once = set()
first_slot = None
order_seq = 0


def price_of(virtual_quote, virtual_token):
    if virtual_token <= 0:
        return 0.0
    return virtual_quote / virtual_token


def observe(event):
    mint = event["mint"]
    slot = event["slot"]
    kind = event["event"]
    coin = coins.get(mint)
    if coin is None:
        coin = Coin(slot)
        coins[mint] = coin
    if kind == "CreateEvent":
        coin.created_slot = slot
        coin.creator = event.get("creator") or event.get("user")
        p = price_of(int(event["virtual_quote_reserves"]),
                     int(event["virtual_token_reserves"]))
        if p > 0:
            coin.first_price = p
            coin.last_price = p
            coin.peak_price = p
        return coin
    if kind != "TradeEvent":
        return coin
    p = price_of(int(event["virtual_quote_reserves"]),
                 int(event["virtual_token_reserves"]))
    if p > 0:
        if coin.first_price == 0.0:
            coin.first_price = p
        coin.last_price = p
        if p > coin.peak_price:
            coin.peak_price = p
        if not coin.snaps or slot - coin.snaps[-1][0] >= 12:
            coin.snaps.append((slot, p))
            while coin.snaps and slot - coin.snaps[0][0] > 2400:
                coin.snaps.popleft()
    coin.real_reserve = int(event["real_quote_reserves"])
    coin.trades += 1
    coin.last_trade_slot = slot
    is_buy = bool(event["is_buy"])
    amount = int(event.get("quote_amount") or event.get("sol_amount") or 0)
    if is_buy:
        coin.buys += 1
        user = event.get("user")
        if user:
            coin.buyers.add(user)
    else:
        coin.sells += 1
        if coin.creator is None:
            coin.creator = event.get("creator")
        if coin.creator and event.get("user") == coin.creator:
            coin.creator_sold = True
    coin.flow.append((slot, is_buy, amount))
    while coin.flow and slot - coin.flow[0][0] > RECENT_SLOTS:
        coin.flow.popleft()
    return coin


def recent_buy_share(coin):
    buy = 0
    sell = 0
    for _, is_buy, amount in coin.flow:
        if is_buy:
            buy += amount
        else:
            sell += amount
    total = buy + sell
    if total <= 0:
        return 0.0, 0
    return buy / total, total


def momentum(coin, slot):
    """Price now vs the snapshot closest to MOMENTUM_LOOKBACK slots ago."""
    if not coin.snaps or coin.last_price <= 0:
        return 1.0
    target = slot - MOMENTUM_LOOKBACK
    base = None
    for s, p in coin.snaps:
        if s <= target:
            base = p
        else:
            break
    if base is None or base <= 0:
        return 1.0
    return coin.last_price / base


def loosen_tier(slot):
    """0 strict, 1/2 slightly looser when distinct-coin pace lags.

    The guardrail needs round trips on 20 distinct coins in six hours
    (roughly 100k slots at recent slot rates, so a pace of one new coin
    per ~4,500 slots). Loosened entries are sized much smaller (see the
    entry loop): they exist to meet the guardrail, not to make the PnL,
    and loose-filter trades have far worse expectancy than strict ones.
    """
    if first_slot is None:
        return 0
    elapsed = slot - first_slot
    done = len(bought_once)
    if done >= 24:
        return 0
    if elapsed > 12000 and done * 7500 < elapsed:
        return 2
    if elapsed > 8000 and done * 4500 < elapsed:
        return 1
    return 0


def entry_score(state, mint, coin, slot, tier):
    """Return a sortable score if the coin passes entry filters, else None."""
    if mint in bought_once or mint in positions:
        return None
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return None
    age = slot - coin.created_slot
    min_real = (MIN_REAL_RESERVE, 4 * SOL, 3 * SOL)[tier]
    min_trades = (MIN_TRADES, 18, 12)[tier]
    min_buyers = (MIN_BUYERS, 12, 8)[tier]
    min_share = (MIN_BUY_SHARE, 0.65, 0.60)[tier]
    min_mom = (MIN_MOMENTUM, 1.01, 1.00)[tier]
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS * (1 + tier):
        return None
    if coin.real_reserve < min_real or coin.real_reserve > MAX_REAL_RESERVE:
        return None
    if coin.trades < min_trades or len(coin.buyers) < min_buyers:
        return None
    if coin.creator_sold:
        return None
    if slot - coin.last_trade_slot > MAX_STALE_SLOTS:
        return None
    if coin.peak_price <= 0 or coin.last_price < coin.peak_price * (1.0 - MAX_DRAWDOWN_FROM_PEAK - 0.05 * tier):
        return None
    share, flow_total = recent_buy_share(coin)
    if share < min_share or flow_total < SOL // 2:
        return None
    mom = momentum(coin, slot)
    if mom < min_mom:
        return None
    cap = state.max_buy_lamports(mint)
    if cap < MIN_STAKE:
        return None
    # Prefer deep curves (bigger allowed stake), strong recent flow and
    # rising price; deterministic tie-break on the mint string.
    score = (coin.real_reserve / SOL) * (0.6 + share) * mom
    return score


def next_client_id():
    global order_seq
    order_seq += 1
    return "b%d" % order_seq


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()

    touched = []
    seen_touched = set()
    for event in batch["events"]:
        observe(event)
        mint = event["mint"]
        if mint not in seen_touched:
            seen_touched.add(mint)
            touched.append(mint)

    # Fills clear our pending flags.
    for fill in batch["fills"]:
        mint = fill.get("mint")
        pos = positions.get(mint) if mint else None
        if pos is not None:
            if fill.get("side") == "buy":
                pos.buy_pending = False
            elif fill.get("side") == "sell":
                pos.sell_pending = False
                if mint not in state.positions:
                    positions.pop(mint, None)

    # Drop tracked positions the account no longer holds and that have no
    # order in flight (harness flatten/complete closes, rejected buys).
    for mint in list(positions):
        pos = positions[mint]
        if mint not in state.positions and not pos.buy_pending and not pos.sell_pending:
            positions.pop(mint, None)

    orders = []
    free = state.free_cash_lamports()

    # --- exits and pyramid adds on held positions ---
    for mint in sorted(state.positions):
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        holding = state.positions[mint]
        pos = positions.get(mint)
        if pos is None:
            pos = Position(slot)
            pos.buy_pending = False
            positions[mint] = pos
        if pos.sell_pending:
            continue
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.virtual_token_reserves <= 0:
            continue
        value = holding.token_amount * curve.virtual_quote_reserves // curve.virtual_token_reserves
        cost = holding.cost_lamports
        ratio = (value / cost) if cost > 0 else 1.0
        if ratio > pos.peak_ratio:
            pos.peak_ratio = ratio
        held = slot - pos.entry_slot
        stale = coin is not None and slot - coin.last_trade_slot > STALE_EXIT_SLOTS
        creator_out = coin is not None and coin.creator_sold
        should_sell = (
            ratio <= STOP_RATIO
            or ratio >= TAKE_PROFIT_RATIO
            or (pos.peak_ratio >= TRAIL_ARM_RATIO and ratio <= pos.peak_ratio * TRAIL_GIVEBACK)
            or (held >= TIME_EXIT_SLOTS and ratio < TIME_EXIT_MAX_RATIO)
            or held >= HARD_TIME_EXIT_SLOTS
            or (stale and ratio < 0.98)
            or (creator_out and ratio < 1.15)
        )
        if should_sell:
            if free < tx:
                continue
            orders.append({
                "side": "sell",
                "client_id": next_client_id(),
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            pos.sell_pending = True
            free -= tx
            continue
        # Pyramid a winner whose momentum is still alive.
        if (pos.adds < MAX_ADDS and not pos.buy_pending
                and ratio >= ADD_MIN_GAIN
                and slot - pos.last_add_slot >= ADD_MIN_GAP_SLOTS
                and coin is not None and not coin.creator_sold
                and coin.peak_price > 0
                and coin.last_price >= coin.peak_price * 0.92):
            cap = state.max_buy_lamports(mint)
            amount = min(cap, ADD_CEILING)
            if amount >= MIN_STAKE and free >= amount + tx:
                orders.append({
                    "side": "buy",
                    "client_id": next_client_id(),
                    "mint": mint,
                    "quote_lamports": amount,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                pos.adds += 1
                pos.last_add_slot = slot
                pos.buy_pending = True
                free -= amount + tx

    # --- fresh entries from coins that traded in this batch ---
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Positions we are selling still count until the fill lands; be strict.
    slots_free = min(slots_free, caps["max_open_positions"] - len(positions))
    if slots_free > 0 and len(orders) < caps["max_orders_per_batch"]:
        tier = loosen_tier(slot)
        candidates = []
        for mint in touched:
            coin = coins.get(mint)
            if coin is None:
                continue
            score = entry_score(state, mint, coin, slot, tier)
            if score is not None:
                candidates.append((score, mint))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _, mint in candidates:
            if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
                break
            cap = state.max_buy_lamports(mint)
            ceiling = (STAKE_CEILING, 80_000_000, 45_000_000)[tier]
            amount = min(cap, ceiling)
            if amount < MIN_STAKE or free < amount + tx:
                continue
            orders.append({
                "side": "buy",
                "client_id": next_client_id(),
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            positions[mint] = Position(slot)
            bought_once.add(mint)
            free -= amount + tx
            slots_free -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
