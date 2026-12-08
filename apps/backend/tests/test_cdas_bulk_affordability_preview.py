from services.cdas_bulk_affordability import planned_capacity


def test_budget_capacity_reserves_requests_and_caps_candidates():
    assert planned_capacity(400, 500) == 126
    assert planned_capacity(400, 2) == 2
    assert planned_capacity(20, 500) == 0
    assert planned_capacity(22, 500) == 0
    assert planned_capacity(23, 500) == 1
    assert planned_capacity(0, 500) == 0
