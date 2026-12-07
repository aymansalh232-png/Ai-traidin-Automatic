from risk_manager import calc_volume

def test_volume_min_lot_rejection():
    # مخاطرة 10 دولار، ووقف 50 دولار، لكن الحد الأدنى للوت 100 (أي 1.0 لوت)
    # هذا سيسبب خسارة 5000 دولار، البوت يجب أن يرفض
    vol, ok, reason = calc_volume(10, 50, balance=1000, min_vol=100, step_vol=100, max_vol=10000)
    assert ok == False
    assert "min lot risks" in reason

def test_volume_valid():
    # مخاطرة 100 دولار، ووقف 50 دولار، الحد الأدنى للوت 1 (0.01 لوت)
    # الحجم المطلوب 2 (0.02 لوت)، وهذا مسموح
    vol, ok, _ = calc_volume(100, 50, balance=10000, min_vol=1, step_vol=1, max_vol=10000)
    assert ok == True
    assert vol == 2
