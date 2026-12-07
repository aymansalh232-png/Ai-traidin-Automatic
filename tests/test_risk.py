from risk_manager import calc_volume
import config

def test_volume_min_lot_rejection():
    vol, ok, reason = calc_volume(10, 50, balance=1000, min_vol=100, step_vol=100, max_vol=10000)
    assert ok == False
    assert "min lot risks" in reason

def test_volume_valid():
    vol, ok, _ = calc_volume(100, 50, balance=10000, min_vol=100, step_vol=100, max_vol=10000)
    assert ok == True
    assert vol == 200
