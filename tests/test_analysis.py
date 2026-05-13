"""F.3-F.5 unit tests."""

from bench_clear.analysis.consistency import cohens_kappa, krippendorff_alpha_nominal
from bench_clear.analysis.pattern_breakdown import aggregate_by_pattern, pair_confusion
from bench_clear.analysis.variant_compare import compare


def test_cohens_kappa_perfect() -> None:
    assert cohens_kappa([0, 1, 0, 1], [0, 1, 0, 1]) == 1.0


def test_cohens_kappa_disagree() -> None:
    k = cohens_kappa([0, 1, 0, 1], [1, 0, 1, 0])
    assert k < 0


def test_krippendorff_perfect() -> None:
    a = krippendorff_alpha_nominal([[1, 1, 1], [0, 0, 0]])
    assert a == 1.0


def test_pattern_aggregate() -> None:
    out = aggregate_by_pattern(
        [
            {"pattern_label": "reentrancy", "correct": True},
            {"pattern_label": "reentrancy", "correct": False},
            {"pattern_label": "oracle", "correct": True},
        ]
    )
    assert out["reentrancy"].accuracy == 0.5
    assert out["oracle"].accuracy == 1.0


def test_pair_confusion() -> None:
    c = pair_confusion([True, True, False, False], [True, False, True, False])
    assert c.both_correct == 1
    assert c.pos_only == 1
    assert c.neg_only == 1
    assert c.both_wrong == 1


def test_variant_delta() -> None:
    d = compare(0.9, 0.4, "p", "v")
    assert d.delta == -0.5
