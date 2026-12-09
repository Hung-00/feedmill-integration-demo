from integration.selfcheck import startup_problems


def test_valid_config_passes():
    assert startup_problems({"BAO": "BAG"}, tolerance_pct=0.5, poll_interval=5) == []


def test_alias_to_unknown_unit_blocks_startup():
    # Lỗi cấu hình mapping phải bị chặn lúc khởi động, không phải sau khi đã đẩy hàng loạt message vào DLQ
    [problem] = startup_problems({"BAO": "BOX"}, tolerance_pct=0.5, poll_interval=5)
    assert "BOX" in problem


def test_bad_numbers_and_simulated_bad_release():
    problems = startup_problems({}, tolerance_pct=0, poll_interval=-1, simulate_failure=True)
    assert len(problems) == 3
