"""Clean hourly Solana paper-trading bot for make.fun (agent-fun/bars-replay/v1).

Paper money only: this program reads bars on stdin and writes orders on stdout.
It opens no network connection, reads no files, clock, environment or secrets,
and uses no randomness, so two runs on the same bars reply byte for byte alike.

Strategy (long only, hourly bars, 72-hour scored window, 7-symbol universe)
---------------------------------------------------------------------------
The prize needs net PnL above an equal-weight buy-and-hold of the whole
universe, with at least 8 trades and drawdown at most 25%.  Costs are about
15 bps a side (10 fee + 5 modelled slippage; pool depth is orders of
magnitude larger than a 25%-of-equity order, so price impact is negligible),
so a round trip must clear roughly 30 bps.  That argues against hourly
churn and for a small number of deliberate rotations.

1. Deploy immediately, diversified.  With no history there is no honest way
   to rank the symbols, and sitting in cash while buy-and-hold rises is the
   surest way to finish below it.  On the first tradable bar the bot buys
   every priced symbol equally, about 92% of equity in total.  (If a warm-up
   already supplied six or more closes per symbol, it skips the basket and
   goes straight to the scored target below.)
2. Rotate every 4 bars into the strongest names.  Each symbol is scored by
   volatility-normalised momentum over 3, 6 and 12 bars
   (return / (hourly volatility * sqrt(horizon)), blended 0.35/0.40/0.25),
   so a quiet steady riser outranks a noisy spike of the same size.  The
   top four symbols with a score above -0.2 are held, weighted by score
   with a mild inverse-volatility tilt, each capped at 24% of equity
   (inside the 25% weight cap).  Concentrating in four of seven is what
   gives the bot a chance to beat the equal-weight basket when momentum
   persists for a few hours, which is the only edge hourly bars offer.
3. Scale gross exposure by the market regime.  The median 6-bar return
   across the universe sets target exposure: 96% in a rising market, 92%
   flat (buy-and-hold is fully invested, so a large cash reserve is a
   drag concentration would first have to repay), 70% falling, 40% in a
   broad sell-off.  Long-only cannot profit
   from a falling tape; the way to beat buy-and-hold there is to hold less
   of it, and the freed cash also funds the next rotation.
4. Cut losers between rebalances.  A position worth 5.5% or more below its
   cost, one that has fallen 6.5% from its peak close since entry while
   still in profit (a trailing stop), or a symbol down 8% in 3 bars is
   sold in full at the next open, with a 10-bar cooldown before that
   symbol can be bought again.  Hourly memecoin volatility makes tighter
   stops pure whipsaw; wider ones would not protect the drawdown limit.
5. Respect the frictions.  Rebalances only trade differences larger than
   3-5% of equity, sells are sent one bar before the buys they fund (sale
   proceeds never fund a same-reply buy), buys are capped by cash, the
   weight room and the minimum notional from the hello message, and no new
   position is opened after tradable bar 66 of the 72-bar window, when a
   30 bps round trip has too little time left to pay for itself.  Orders
   carry a 400 bps (buy) / 600 bps (sell) slippage cap versus the decision
   close: wide enough that ordinary hourly gaps still fill, tight enough
   not to chase a spike or dump into a vacuum.  A refused order is simply
   reconsidered at the next rebalance or, for stops, the next bar.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

TOP_N = 4
REBALANCE_EVERY = 4
FIRST_REBALANCE = 4
LAST_ENTRY_BAR = 66
MAX_WEIGHT = 0.24
INITIAL_GROSS = 0.92
STOP_LOSS = 0.945          # sell at 5.5% below cost
TRAIL_DRAWDOWN = 0.935     # sell 6.5% below peak close, if still in profit
CRASH_3BAR = -0.08
COOLDOWN_BARS = 10
BUY_SLIPPAGE_BPS = 400
SELL_SLIPPAGE_BPS = 600
MIN_SCORE = -0.2

closes = {}        # symbol -> [close, ...] in arrival order (gaps add nothing)
peak_close = {}    # symbol -> highest close seen while the position is held
cooldown_until = {}  # symbol -> first tradable bar it may be bought again
pending_target = None  # {symbol: target fraction of equity} awaiting sale proceeds
started = False


def ret(symbol, bars):
    """Simple return over the last `bars` closes, or None without the history."""
    hist = closes.get(symbol, [])
    if len(hist) <= bars or hist[-1 - bars] <= 0:
        return None
    return hist[-1] / hist[-1 - bars] - 1.0


def volatility(symbol):
    """RMS hourly return over the last 12 bars, floored and capped."""
    hist = closes.get(symbol, [])
    rets = [hist[i] / hist[i - 1] - 1.0 for i in range(max(1, len(hist) - 12), len(hist))
            if hist[i - 1] > 0]
    if not rets:
        return 0.008
    rms = math.sqrt(sum(r * r for r in rets) / len(rets))
    return min(0.03, max(0.002, rms))


def score(symbol):
    """Volatility-normalised momentum blend; None until 3 bars of history."""
    vol = volatility(symbol)
    parts = []
    for bars, weight in ((3, 0.35), (6, 0.40), (12, 0.25)):
        r = ret(symbol, bars)
        if r is not None:
            parts.append((weight, r / (vol * math.sqrt(bars))))
    if not parts:
        return None
    return sum(w * z for w, z in parts) / sum(w for w, _ in parts)


def gross_exposure(symbols):
    """Target fraction of equity invested, from the median 6-bar return."""
    rets = sorted(r for r in (ret(s, 6) for s in symbols) if r is not None)
    if not rets:
        return 0.92
    median = rets[len(rets) // 2] if len(rets) % 2 else 0.5 * (rets[len(rets) // 2 - 1] + rets[len(rets) // 2])
    if median >= 0.005:
        return 0.96
    if median >= -0.005:
        return 0.92
    if median >= -0.02:
        return 0.70
    return 0.40


def target_weights(state, tradable_bar):
    """{symbol: fraction of equity} for the top momentum names, capped."""
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    ranked = []
    for symbol in symbols:
        if state.close(symbol) is None:
            continue
        if tradable_bar < cooldown_until.get(symbol, -1):
            continue
        z = score(symbol)
        if z is not None and z > MIN_SCORE:
            ranked.append((z, symbol))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    ranked = ranked[:TOP_N]
    if not ranked:
        return {}
    raw = {}
    for z, symbol in ranked:
        vol_tilt = min(1.8, max(0.7, volatility(symbol) / 0.008))
        raw[symbol] = (0.6 + max(z, 0.0)) / vol_tilt
    gross = gross_exposure(symbols)
    weights = {}
    remaining = gross
    pool = dict(raw)
    # Water-fill: scale the pool to the remaining gross, pin any name that
    # would pass the cap at the cap, and redistribute what is left.
    while pool:
        total = sum(pool.values())
        over = [s for s in pool if remaining * pool[s] / total > MAX_WEIGHT]
        if not over:
            for s in pool:
                weights[s] = remaining * pool[s] / total
            break
        for s in over:
            weights[s] = MAX_WEIGHT
            remaining -= MAX_WEIGHT
            del pool[s]
        if remaining <= 0:
            break
    return weights


def min_notional(state):
    return int(state.hello["fees"]["min_notional_quote_units"])


def buy_orders(state, target, tradable_bar):
    """Buys that move held weights up toward `target`, within cash and caps."""
    orders = []
    cash = state.cash
    cap = state.hello["caps"]["max_orders_per_bar"]
    for symbol in sorted(target, key=lambda s: (-target[s], s)):
        if len(orders) >= cap:
            break
        if tradable_bar < cooldown_until.get(symbol, -1):
            continue
        held = state.positions.get(symbol)
        current = state.value(symbol, held.qty) if held else 0
        want = int(target[symbol] * state.equity) - current
        # Only top up by a material amount; a brand-new position must also
        # clear the same bar so dust positions never appear.
        if want < 0.03 * state.equity:
            continue
        amount = min(want, cash, state.weight_room(symbol))
        if amount < min_notional(state):
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        cash -= amount
    return orders


def sell_order(symbol, qty):
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": SELL_SLIPPAGE_BPS}


def stop_sells(state, tradable_bar):
    """Full exits for positions breaching the loss, trailing or crash rules."""
    orders = []
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        if value <= 0 or held.cost <= 0:
            continue
        close = closes.get(symbol, [None])[-1]
        peak = peak_close.get(symbol)
        crashed = ret(symbol, 3)
        hit = (
            value <= STOP_LOSS * held.cost
            or (peak and close and close <= TRAIL_DRAWDOWN * peak
                and value >= 1.02 * held.cost)
            or (crashed is not None and crashed <= CRASH_3BAR)
        )
        if hit:
            orders.append(sell_order(symbol, held.qty))
            cooldown_until[symbol] = tradable_bar + COOLDOWN_BARS
            peak_close.pop(symbol, None)
    return orders


def rebalance(state, tradable_bar):
    """One rotation: sell what the target drops or trims, defer funded buys."""
    global pending_target
    target = target_weights(state, tradable_bar)
    sells = []
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        if value <= 0:
            continue
        want = target.get(symbol, 0.0) * state.equity
        if symbol not in target:
            sells.append(sell_order(symbol, held.qty))
            peak_close.pop(symbol, None)
        elif value - want > 0.05 * state.equity:
            excess_qty = held.qty * int(value - want) // value
            if excess_qty > 0 and value - want >= min_notional(state):
                sells.append(sell_order(symbol, excess_qty))
    if sells:
        # Proceeds land at the next open; send the buys then, not now.
        pending_target = target
        return sells[: state.hello["caps"]["max_orders_per_bar"]]
    return buy_orders(state, target, tradable_bar)


def on_batch(state, batch):
    global pending_target, started
    fresh = set()
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        close = float(bar["c"])
        closes.setdefault(symbol, []).append(close)
        fresh.add(symbol)
        if symbol in state.positions:
            peak_close[symbol] = max(peak_close.get(symbol, close), close)
    for symbol in list(peak_close):
        if symbol not in state.positions:
            del peak_close[symbol]
    if state.warming_up:
        return []

    tradable_bar = state.seq - state.warmup_bars

    # Stops run every bar and outrank everything else; a pending rotation's
    # buys wait one more bar rather than compete with an exit.
    stops = stop_sells(state, tradable_bar)
    if stops:
        if pending_target is not None:
            for order in stops:
                pending_target.pop(order["symbol"], None)
        return stops[: state.hello["caps"]["max_orders_per_bar"]]

    if not started:
        started = True
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if state.close(s["symbol"]) is not None]
        if not symbols:
            started = False
            return []
        if all(len(closes.get(s, [])) > 6 for s in symbols):
            return rebalance(state, tradable_bar)
        each = INITIAL_GROSS / len(symbols)
        return buy_orders(state, {s: each for s in symbols}, tradable_bar)

    if pending_target is not None:
        target, pending_target = pending_target, None
        if tradable_bar <= LAST_ENTRY_BAR:
            return buy_orders(state, target, tradable_bar)
        return []

    if (tradable_bar >= FIRST_REBALANCE
            and (tradable_bar - FIRST_REBALANCE) % REBALANCE_EVERY == 0
            and tradable_bar <= LAST_ENTRY_BAR):
        return rebalance(state, tradable_bar)
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
