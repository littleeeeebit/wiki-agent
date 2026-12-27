"""Exact small samples and hand-computable bootstrap limits."""

import pytest

from eval import small_sample_stats as stats


def cells(name, a, b, cost=(100, 85)):
    for arm, results, tokens in zip("AB", (a, b), cost):
        for rep, score in enumerate(results):
            yield dict(id=name, arm=arm, rep=rep, checks=[score >= 1, score >= 2], critical=False,
                       tokens=tokens, elapsed_ms=30, tool_calls=0, redundant_verify_ratio=0,
                       false_done_flag=False, out_of_scope_churn=0)


def test_exact_two_sided_tests_and_tied_signed_ranks():
    assert stats.sign_flip([0, 1, 1, 1]) == .25
    assert stats.sign_flip([1e-15] * 3) == .25
    assert stats.sign_flip([-1, 2, 3]) == .5
    assert stats.sign_flip([0, 0]) == stats.mcnemar(0, 0) == 1
    assert stats.mcnemar(1, 5) == 14 / 64
    assert stats.signed_ratios([1, 1]) == {"n": 2, "nonzero": 0, "wilcoxon_p": 1, "hl_ratio": 1}
    result = stats.signed_ratios([.5, .5, .25, 1])
    assert result["nonzero"] == 3 and result["wilcoxon_p"] == .25
    assert result["hl_ratio"] == pytest.approx(.5)
    # Two tied smallest ranks can produce the observed tail or a more extreme one.
    assert stats.signed_ratios([.5, 2, 4, 8])["wilcoxon_p"] == 6 / 16
    assert stats.signed_ratios([1, 4])["hl_ratio"] == pytest.approx(2)


def test_adjustment_is_monotone_in_rank_and_retains_labels():
    assert stats.bh({"d": .8, "b": .03, "a": .01, "c": .03}) == pytest.approx(
        {"a": .04, "b": .04, "c": .04, "d": .8})


def test_fraction_repeatability_and_exact_denominators():
    rows = list(cells("good", [0, 1, 2], [2] * 3)) + list(cells("bad", [2] * 3, [0] * 3))
    rows[-1]["infra"] = "timeout"
    result = stats.summarize(rows, draws=200)
    assert result["infra"] == {"cells": {"A": 0, "B": 1}, "excluded_tasks": ["bad"]}
    assert result["n"] == 1 and result["paired_replicates"] == 3
    base = result["tasks"]["good"]["A"]
    assert base["quality"] == .5 and base["pass@1"] == 1 / 3 and base["pass^3"] == 0
    assert result["arms"]["B"]["pass^3"] == 1
    assert result["discordant"] == [0, 1] and result["mcnemar_p"] == result["permutation_p"] == 1
    assert result["quality_ci"] == [.5, .5] and result["efficiency_ratio"] == pytest.approx(85 / 300)
    assert result["ratios"]["tool_calls"]["n"] == 0
    assert result["rope_efficiency"] == result["rope_quality"] == 1
    assert result["secondary_q"] == stats.bh(result["secondary_p"])
    with pytest.raises(ValueError, match="Incomplete"):
        stats.summarize(rows[:-1])
    with pytest.raises(ValueError, match="Duplicate"):
        stats.summarize(rows + rows[:1])


def test_whole_tasks_move_together_and_bayesian_weights_are_paired():
    # With two task deltas +.5 and -.5 the Bayesian bootstrap is uniform on [-.5, .5].
    rows = [*cells("up", [0, 1, 2], [2] * 3), *cells("down", [2] * 3, [0, 1, 2])]
    result = stats.summarize(rows, draws=4000, seed=512)
    assert result["delta_quality"] == 0 and result["quality_ci"] == [-.5, .5]
    assert result["rope_quality"] == pytest.approx(.47, abs=.025)
    assert result["rope_efficiency"] == pytest.approx(.5, abs=.025)
    assert result == stats.summarize(reversed(rows), draws=4000, seed=512)


def test_helium_quality_percentile_preserves_exact_zero():
    # Passed probes out of six, in the published fresh-01 task order.
    scores = [(4, 2), (4, 4), (0, 0), (0, 2), (6, 6), (1, 3),
              (0, 2), (0, 0), (3, 4), (4, 6), (0, 0), (0, 2)]

    def reps(count):
        return [min(2, max(0, count - 2 * i)) for i in range(3)]

    rows = [r for i, (a, b) in enumerate(scores) for r in cells(f"{i:02}", reps(a), reps(b))]
    result = stats.summarize(rows)
    assert result["delta_quality"] == result["permutation_p"] == 1 / 8
    assert result["quality_ci"] == [0, 17 / 72]
    assert result["rope_quality"] == .9455


def test_efficiency_requires_known_cost_and_success_on_both_arms():
    rows = list(cells("tie", [2] * 3, [2] * 3))
    result = stats.summarize(rows, draws=50)
    assert result["rope_quality"] == 0 and result["rope_efficiency"] == 1
    for row in rows[:3]:
        row["critical"] = True
    result = stats.summarize(rows, draws=50)
    assert result["arms"]["A"]["passes"] == 0 and result["efficiency_ci"] == [None, None]
    assert result["rope_efficiency"] == 0
    rows[1]["tokens"] = None
    with pytest.raises(ValueError, match="measurement"):
        stats.summarize(rows)
