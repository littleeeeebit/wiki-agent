from main import oneshot_profile as profile
from main.oneshot_eval_view import evaluation_spend


def test_reported_partial_subscription_and_interrupted_turns(monkeypatch):
    monkeypatch.setattr(profile, "estimate", lambda role: 2.0)
    spend = profile.charged({}, "build", False, 892.82, 10)
    spend = profile.charged(spend, "build", False, None, 4)
    spend = profile.charged(spend, "build", False, 0.25, 3, partial=True)
    spend = profile.charged(spend, "build", True, None, 1)
    spend = profile.cut(spend, "build", False, 50, 20)
    assert spend["measured_usd"] == 893.07 and spend["estimated_usd"] == 6
    assert spend["usd"] == 899.07 and spend["max"] == {"build": 892.82}
    assert spend["unknown"] == 3 and spend["subscription_calls"] == 1
    stopped = profile.cut(spend, "build", True, 50, 20)
    assert stopped["usd"] == spend["usd"] and stopped["longest"] == {"build": 10}
    assert stopped["unknown"] == 4 and stopped["subscription_calls"] == 2


def test_legacy_unpriced_turns_do_not_become_reported_dollars():
    old = {"usd": 79926, "unknown": 83, "calls": 100}
    spend = profile.charged(old, "build", False, 0.1, 3)
    assert spend["legacy_usd"] == old["usd"] and spend["calls"] == 101
    assert spend["measured_usd"] == spend["usd"] == 0.1
    assert profile.ledger({"usd": 5})["measured_usd"] == 5


def test_cli_evaluation_is_not_counted_again_as_build_spend():
    spend = profile.charged({"usd": 5}, "watch", False, 0.25, 1)
    assert spend["measured_usd"] == 5.25
    view = evaluation_spend({"spend": spend, "measures": [{"eye": {"usd": 0.25}, "ear": {"usd": 0.5}}]})
    assert view["measured_usd"] == 5 and view["eval_usd"] == 0.75
