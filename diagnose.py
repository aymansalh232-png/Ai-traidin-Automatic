"""
Diagnostic tool for AYMAN TRADER strategy.
Reads CSV data, samples candles evenly across the period, calls analyze(),
and prints everything: signal, scores, market context, snap lengths.

Usage:
    python diagnose.py --csv-dir bt_data --samples 30
"""
import argparse
import bisect
import collections
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from backtest import load_csv, load_strategy, DEFAULT_SNAP, DEFAULT_NEEDS

TF_SEC = config.TF_SECONDS


def build_snap(data, base, i, T, needs, snap_bars):
    snap = {tf: [] for tf in ("1M", "5M", "15M", "1H")}
    for tf in needs:
        bars = data.get(tf) or []
        if not bars:
            continue
        if tf == base:
            k = i + 1
        else:
            close_times = [b["t"] + TF_SEC[tf] for b in bars]
            k = bisect.bisect_right(close_times, T)
        n = snap_bars.get(tf, 220)
        snap[tf] = bars[max(0, k - n):k]
    return snap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--strategy", default="strategy")
    ap.add_argument("--samples", type=int, default=30)
    args = ap.parse_args()

    name, mod, applied = load_strategy(args.strategy)
    print("Strategy:", name, applied)

    base = getattr(mod, "BASE_TF", "5M")
    needs = list(getattr(mod, "NEEDS", DEFAULT_NEEDS))
    snap_bars = dict(DEFAULT_SNAP)
    snap_bars.update(getattr(mod, "SNAP_BARS", {}))
    warmup = getattr(mod, "WARMUP", 2600)

    print("BASE_TF=%s  NEEDS=%s  WARMUP=%d" % (base, needs, warmup))

    needed = list(set(needs + [base]))
    data = {}
    for tf in needed:
        bars = load_csv(args.csv_dir, tf)
        if not bars:
            print("[FATAL] missing %s.csv in %s" % (tf, args.csv_dir))
            return
        data[tf] = bars
        print("%s: %d candles  %s -> %s" % (tf, len(bars), bars[0]["t"], bars[-1]["t"]))

    bars = data[base]
    if len(bars) <= warmup + 10:
        print("[FATAL] base has %d candles, needs > %d" % (len(bars), warmup + 10))
        return

    for tf in needs:
        if tf not in data:
            print("[BUG] NEEDS contains '%s' but no data loaded" % tf)
            return
        if len(data[tf]) < snap_bars.get(tf, 220):
            print("[WARN] %s has only %d candles, SNAP wants %d" %
                  (tf, len(data[tf]), snap_bars.get(tf, 220)))

    step = max(1, (len(bars) - warmup) // args.samples)
    signals = collections.Counter()
    bull_scores = []
    bear_scores = []

    for i in range(warmup, len(bars), step):
        c = bars[i]
        T = c["t"] + TF_SEC[base]
        snap = build_snap(data, base, i, T, needs, snap_bars)
        mid = c["c"]
        bid, ask = mid - 0.5, mid + 0.5
        try:
            res = mod.analyze(snap, bid, ask)
        except Exception as e:
            print("[ERROR] analyze @ %s: %s: %s" % (c["t"], type(e).__name__, e))
            continue

        sig = res.get("signal", "?")
        signals[sig] += 1
        bull = res.get("raw_bull_score")
        bear = res.get("raw_bear_score")
        if isinstance(bull, (int, float)):
            bull_scores.append(bull)
        if isinstance(bear, (int, float)):
            bear_scores.append(bear)

        print("\n--- sample @ %s ---" % c["t"])
        print("  signal=%s score=%s required=%s" % (sig, res.get("score"), res.get("required_score")))
        print("  bull=%s bear=%s" % (bull, bear))
        print("  reasons: %s" % res.get("reasons"))
        print("  market:")
        for m in (res.get("market") or []):
            print("    . %s" % m)
        print("  snap lens: " + ", ".join("%s=%d" % (tf, len(snap[tf])) for tf in snap))

    print("\n=== SUMMARY ===")
    print("signals:", dict(signals))
    if bull_scores:
        print("bull score: min=%d max=%d avg=%.2f" % (min(bull_scores), max(bull_scores), statistics.mean(bull_scores)))
        print("bull histogram:", dict(collections.Counter(bull_scores)))
    if bear_scores:
        print("bear score: min=%d max=%d avg=%.2f" % (min(bear_scores), max(bear_scores), statistics.mean(bear_scores)))
        print("bear histogram:", dict(collections.Counter(bear_scores)))


if __name__ == "__main__":
    main()
