from dataclasses import asdict

import pytest

from backend.Research.rl_environment.runtime_meter import GenerationMeter, check_response


@pytest.mark.parametrize('depth', [1, 3, 5])
def test_instrumented_decode_counts_executed_passes_and_stops_before_budget_overrun(depth):
    meter = GenerationMeter('local-loop', 4)
    state = 0
    while meter.begin_token():
        for _ in range(depth):
            state += 1
            meter.recurrent_pass_completed()
        meter.complete_token()
    assert state == 4 * depth
    report = {'id': 'local-loop', 'usage': {'completion_tokens': 4}, 'sievance_execution': asdict(meter.execution())}
    assert check_response(report, maximum=4, depth=depth, require_tokens=True) == meter.execution()
    with pytest.raises(ValueError, match='completion-token limit'):
        check_response(report, maximum=3, depth=depth, require_tokens=True)
    with pytest.raises(ValueError, match='requested recurrent passes'):
        check_response(report, maximum=4, depth=depth + 1, require_tokens=True)


def test_advertised_depth_cannot_substitute_for_execution_counters():
    response = {'id': 'metadata-only', 'usage': {'completion_tokens': 1}, 'recurrent_depth': 3}
    with pytest.raises(ValueError, match='execution counters'):
        check_response(response, maximum=1, depth=3, require_tokens=True)
