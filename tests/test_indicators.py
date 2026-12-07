from indicators import detect_fvg, detect_order_block, detect_liquidity_sweep, price_in_zone

def make_candles(n):
    return [{"t": i*300, "o": 100, "h": 105, "l": 95, "c": 100} for i in range(n)]

def test_fvg_validity():
    candles = make_candles(10)
    candles[5] = {"t": 1500, "o": 100, "h": 110, "l": 100, "c": 110}
    candles[6] = {"t": 1800, "o": 110, "h": 120, "l": 110, "c": 120}
    
    # نجعل الشموع اللاحقة تغلق فوق قاع الفجوة (105) حتى لا يتم كسرها
    # ونضع قاع الشمعة 7 عند 109 حتى لا تتكون فجوة جديدة
    candles[7] = {"t": 2100, "o": 120, "h": 125, "l": 109, "c": 120}
    candles[8] = {"t": 2400, "o": 120, "h": 125, "l": 115, "c": 120}
    candles[9] = {"t": 2700, "o": 120, "h": 125, "l": 115, "c": 120}
    
    fvg = detect_fvg(candles, "BUY", lookback=10)
    assert fvg is not None
    assert fvg["low"] == 105
    assert fvg["high"] == 110

def test_price_in_zone():
    zone = {"low": 100, "high": 110}
    assert price_in_zone(105, zone, atr_val=5, max_atr_dist=1.0) == True
    assert price_in_zone(115, zone, atr_val=5, max_atr_dist=1.0) == True
    assert price_in_zone(120, zone, atr_val=5, max_atr_dist=1.0) == False
