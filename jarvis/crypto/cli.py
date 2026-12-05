"""Terminal commands for the paper-trading bots (crypto, and gold with --bot gold)."""

from __future__ import annotations

import time
from datetime import datetime


def _money(x: float, sign: bool = False) -> str:
    s = f"${abs(x):,.2f}"
    return (("+" if x >= 0 else "-") if sign else ("-" if x < 0 else "")) + s


def print_status(bot) -> None:
    s = bot.status(live_prices=True)
    st, cfg = s["strategy"], s["settings"]
    tf = f"{st['timeframe'] // 60}-hour" if st["timeframe"] % 60 == 0 else f"{st['timeframe']}-minute"
    print(f"Strategy: {st['name']} on {tf} candles ({', '.join(cfg['coins'])})")
    if s.get("market_hours") and not s["market_open"]:
        print("The gold market is closed right now (it trades Sunday 6pm to Friday 5pm New York time).")
    print(f"Paper balance: {_money(s['balance'])}  (started {_money(cfg['start_balance'])}, "
          f"total {_money(s['pnl_total'], True)} / {s['pnl_total_pct']:+.2f}%, today {_money(s['pnl_today'], True)})")
    print(f"Closed trades: {s['trade_count']}" + (f", win rate {s['win_rate']:.0%}, avg {s['avg_r']:+.2f}R" if s["trade_count"] else ""))
    for p in s["positions"]:
        u = "" if p["unrealized"] is None else f", open P&L {_money(p['unrealized'], True)}"
        print(f"  OPEN {p['coin']} {p['side']} {p['qty']:.6g} @ {p['entry']:,.6g}, stop {p['stop']:,.6g}, "
              f"target {p['target'] if p['target'] is None else format(p['target'], ',.6g')}{u}")
    for p in s["pending"]:
        if p.get("market"):
            print(f"  WAITING to {p['side']} {p['coin']} when the market opens")
        else:
            print(f"  WAITING limit {p['side']} {p['coin']} @ {p['price']:,.6g} ({p['bars_left']} candles left)")
    if s["paused"]:
        print("The bot is paused: it manages open trades but opens no new ones.")


def main(action: str, months: int = 12, which: str = "crypto") -> None:
    from .paper import GOLD_LOCK_PATH, LOCK_PATH, BotRunner, PaperBot, gold_bot
    if action == "gold-research":
        from .gold import main as gold_main
        rep = gold_main()
        f, a = rep["full"], rep["after"]
        print(f"\n{rep['name']} on gold, {rep['data']['start']} to {rep['data']['end']}: {f['trades']} trades, "
              f"win rate {f['win_rate']:.0%}, return {f['ret_pct']:+.1f}%, worst drop {f['max_dd_pct']:.1f}%.")
        print(f"Since {rep['data']['split']}: {a['trades']} trades, win rate {a['win_rate']:.0%}, "
              f"return {a['ret_pct']:+.1f}%.")
        return
    if action == "scan":
        from .scan import main as scan_main
        res = scan_main()
        print("\nSetups that passed every check (best return per drawdown first):")
        for rep in res["reports"][:8]:
            o = rep["oos"]
            print(f"  {rep['name']} on {rep['tf']}-minute candles ({rep['entry']} entries): "
                  f"{o['ret_pct']:+.1f}% with a worst drop of {o['max_dd_pct']:.1f}%, win rate {o['win_rate']:.0%}")
        if not res["reports"]:
            print("  none")
        return
    if action == "research":
        from .research import main as research_main
        res = research_main(months=months)
        w = res.get("winner")
        if w:
            print(f"\nBest strategy: {res['winner_report']['name']} on {w['tf']}-minute candles, "
                  f"{w['entry']} entries, settings {w['params']}.")
            print("The bot will use it the next time it starts.")
        else:
            print("\nNo strategy passed every check on this data, so the bot keeps the strategy it already had.")
        return
    bot = gold_bot() if which == "gold" else PaperBot()
    if action == "reset":
        bot.reset()
        print(f"Paper account reset to {_money(bot.settings.start_balance)}.")
    elif action == "status":
        print_status(bot)
    elif action == "run":
        runner = BotRunner(bot, GOLD_LOCK_PATH if which == "gold" else LOCK_PATH, log=print, name=f"{which}-paper-bot")
        print_status(bot)
        tf = bot.settings.timeframe
        print(f"\nPaper {which} bot running. It checks the market each time a "
              f"{f'{tf // 60}-hour' if tf % 60 == 0 else f'{tf}-minute'} candle closes. Press Ctrl+C to stop.\n")
        runner.start()
        try:
            while True:
                time.sleep(1)
                if runner.blocked:
                    print("Another Jarvis window is already running the bot on this computer. Stopping this one.")
                    break
        except KeyboardInterrupt:
            print(f"\nStopped at {datetime.now():%H:%M}. State is saved; run it again any time.")
        finally:
            runner.stop()
