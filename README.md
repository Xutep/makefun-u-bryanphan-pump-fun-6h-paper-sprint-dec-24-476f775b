# Pump.fun 6H Paper Sprint bot

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/Xutep/makefun-u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/Xutep/makefun-u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). Paper money only; no real funds
are traded. Competition page:
https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b

## Strategy

Most fresh pump.fun coins die within minutes, so the bot never buys a launch
blind. It watches every coin's trade stream and only buys after strangers
have proven demand:

- the bonding curve already holds at least 6 SOL of real reserves;
- at least 25 trades from at least 16 distinct buyers, with at least 70% of
  recent flow on the buy side;
- price still near its peak and rising over the last few minutes (momentum
  alive, not a corpse bounce);
- the creator has not sold.

Orders use tight slippage limits (3% buys, 8% sells): in a fast pump the
two-slot latency otherwise fills entries far above the signal price. Position
size is the harness cap (1% of real reserves) up to a fixed ceiling; a trade
that moves into profit is pyramided once or twice while momentum holds, since
the cap keeps a first entry small. Exits are mechanical and fast: a 15% hard
stop, a trailing stop once up 15%, a take-profit scalp at +25% (holding for
moonshots gave the gains back in local grading), a creator-sell eject, and
time/staleness exits so the five position slots keep recycling into fresh
candidates (the guardrail needs round trips on at least 20 distinct coins).
If the distinct-coin pace falls behind what a six-hour window needs, entry
filters loosen slightly in tiers, but those entries are sized much smaller:
they exist to meet the guardrail, not to make the PnL.

No clock, no randomness, no network: decisions depend only on the event
stream, so both graded executions produce identical action logs.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` Python shim
- `LICENSE` — MIT
