import math

import numpy as np
import polars as pl
import pytest

from oberbaum.evaluation import (
    AblationVariant,
    Outcome,
    build_reference,
    classify_predictions,
    divergent_same_codes,
    is_calibration_code,
    nearest_codes_by_embedding,
    predictions_for,
    summarize_outcomes,
    wilson_interval,
)

# Codes and titles come from ICD-10-CM April 2025 (CDC tabular XML) and ICD-10 WHO 2019.
# The rows follow the layout of the match CSVs written by `oberbaum graph match`.
MATCH_COLUMNS = [
    "from_icd_code",
    "to_icd_code",
    "is_match",
    "match_type",
    "title_score",
]
matches = pl.DataFrame(
    [
        ("A925", "A925", True, "match_code_and_description", 0.93),
        ("A920", "A920", False, "match_code", 0.41),
        ("S5252", "S525", True, "uphill_match", 0.88),
        ("S52521", None, False, "not_found", None),
        ("E083", None, False, "not_found", None),
    ],
    schema=MATCH_COLUMNS,
    orient="row",
)
who_codes = {"A92", "A925", "A920", "S52", "S525", "E13", "E133"}


@pytest.fixture
def reference():
    """Source code -> WHO code pairs, as build_reference returns them."""
    return pl.DataFrame(
        {
            "source_code": ["A925", "A920", "S5252", "S52521", "E083"],
            "reference_code": ["A925", "A920", "S525", "S525", "E133"],
        }
    )


class TestBuildReference:
    def test_it_links_source_and_who_codes_through_a_shared_snomed_concept(self):
        # Layout of the OMOP extraction read in notebooks/mappings_validation.py;
        # 3928002 is the SNOMED CT concept "Zika virus disease".
        omop_rows = pl.DataFrame(
            {
                "vocabulary_id": ["ICD10CM", "ICD10"],
                "concept_code": ["A92.5", "A92.5"],
                "concept_code_2": ["3928002", "3928002"],
            }
        )

        reference = build_reference(omop_rows, "ICD10CM", who_codes={"A925"})

        expected = pl.DataFrame({"source_code": ["A925"], "reference_code": ["A925"]})
        assert reference.equals(expected)

    def test_it_drops_who_codes_absent_from_the_who_files(self):
        omop_rows = pl.DataFrame(
            {
                "vocabulary_id": ["ICD10CM", "ICD10"],
                "concept_code": ["A92.5", "A92.5"],
                "concept_code_2": ["3928002", "3928002"],
            }
        )

        reference = build_reference(omop_rows, "ICD10CM", who_codes={"A920"})

        assert reference.is_empty()


class TestPredictionsFor:
    def test_full_framework_keeps_only_validated_matches(self):
        predictions = predictions_for(matches, AblationVariant.FULL, who_codes)

        predicted = dict(
            predictions.select("source_code", "predicted_code").iter_rows()
        )
        expected = {
            "A925": "A925",
            "A920": None,
            "S5252": "S525",
            "S52521": None,
            "E083": None,
        }
        assert predicted == expected

    def test_code_only_accepts_any_shared_code_regardless_of_the_title(self):
        predictions = predictions_for(matches, AblationVariant.CODE_ONLY, who_codes)

        predicted = dict(
            predictions.select("source_code", "predicted_code").iter_rows()
        )
        expected = {
            "A925": "A925",
            "A920": "A920",
            "S5252": None,
            "S52521": None,
            "E083": None,
        }
        assert predicted == expected

    def test_code_and_embedding_drops_the_uphill_matches(self):
        predictions = predictions_for(
            matches, AblationVariant.CODE_AND_EMBEDDING, who_codes
        )

        predicted = dict(
            predictions.select("source_code", "predicted_code").iter_rows()
        )
        assert predicted["S5252"] is None

    def test_code_and_hierarchy_climbs_to_the_longest_who_prefix_without_embeddings(
        self,
    ):
        predictions = predictions_for(
            matches, AblationVariant.CODE_AND_HIERARCHY, who_codes
        )

        predicted = dict(
            predictions.select("source_code", "predicted_code").iter_rows()
        )
        expected = {
            "A925": "A925",
            "A920": "A920",
            "S5252": "S525",
            "S52521": "S525",
            "E083": None,
        }
        assert predicted == expected


class TestClassifyPredictions:
    def test_it_labels_each_source_code_with_its_outcome(self, reference):
        predictions = pl.DataFrame(
            {
                "source_code": ["A925", "A920", "S5252", "S52521", "E083", "W5522"],
                "predicted_code": ["A925", None, "S52", "S525", "E08", "W55"],
            }
        )

        classified = classify_predictions(predictions, reference)

        outcomes = dict(classified.select("source_code", "outcome").iter_rows())
        expected = {
            "A925": Outcome.EXACT,
            "A920": Outcome.MISSED,
            "S5252": Outcome.BROADER,
            "S52521": Outcome.EXACT,
            "E083": Outcome.INCORRECT,
            "W5522": Outcome.UNVERIFIABLE,
        }
        assert outcomes == expected

    def test_it_accepts_any_of_several_reference_codes(self):
        reference = pl.DataFrame(
            {"source_code": ["E083", "E083"], "reference_code": ["E133", "E139"]}
        )
        predictions = pl.DataFrame(
            {"source_code": ["E083"], "predicted_code": ["E139"]}
        )

        classified = classify_predictions(predictions, reference)

        assert classified["outcome"].to_list() == [Outcome.EXACT]


class TestSummarizeOutcomes:
    @pytest.fixture
    def classified(self):
        outcomes = (
            [Outcome.EXACT] * 6
            + [Outcome.BROADER] * 2
            + [Outcome.INCORRECT] * 2
            + [Outcome.MISSED] * 2
            + [Outcome.UNVERIFIABLE] * 3
            + [Outcome.UNMAPPED] * 1
        )
        return pl.DataFrame({"outcome": outcomes})

    def test_hierarchy_aware_metrics_count_broader_codes_as_correct(self, classified):
        summary = summarize_outcomes(classified, hierarchy_aware=True)

        expected_precision = 8 / 10
        expected_recall = 8 / 12
        expected_f1 = (
            2
            * expected_precision
            * expected_recall
            / (expected_precision + expected_recall)
        )
        assert summary["precision"] == pytest.approx(expected_precision)
        assert summary["recall"] == pytest.approx(expected_recall)
        assert summary["f1_score"] == pytest.approx(expected_f1)

    def test_strict_metrics_count_broader_codes_as_incorrect(self, classified):
        summary = summarize_outcomes(classified, hierarchy_aware=False)

        assert summary["precision"] == pytest.approx(6 / 10)
        assert summary["recall"] == pytest.approx(6 / 12)

    def test_it_reports_coverage_over_all_source_codes(self, classified):
        summary = summarize_outcomes(classified, hierarchy_aware=True)

        expected_coverage = 13 / 16
        assert summary["coverage"] == pytest.approx(expected_coverage)

    def test_it_returns_every_outcome_count(self, classified):
        summary = summarize_outcomes(classified, hierarchy_aware=True)

        counts = {outcome: summary[outcome] for outcome in Outcome}
        expected = {
            Outcome.EXACT: 6,
            Outcome.BROADER: 2,
            Outcome.INCORRECT: 2,
            Outcome.MISSED: 2,
            Outcome.UNVERIFIABLE: 3,
            Outcome.UNMAPPED: 1,
        }
        assert counts == expected

    def test_it_returns_nan_metrics_when_nothing_is_in_the_reference(self):
        classified = pl.DataFrame({"outcome": [Outcome.UNVERIFIABLE]})

        summary = summarize_outcomes(classified, hierarchy_aware=True)

        assert math.isnan(summary["recall"])


class TestWilsonInterval:
    def test_it_gives_the_closed_form_upper_bound_when_there_are_no_successes(self):
        low, high = wilson_interval(0, 10)

        expected_high = 1.96**2 / (10 + 1.96**2)
        assert (low, high) == pytest.approx((0.0, expected_high))

    def test_it_is_symmetric_around_one_half(self):
        low, high = wilson_interval(5, 10)

        assert low + high == pytest.approx(1.0)

    def test_it_is_undefined_without_trials(self):
        low, high = wilson_interval(0, 0)

        assert math.isnan(low) and math.isnan(high)


class TestIsCalibrationCode:
    def test_it_keeps_codes_of_the_same_category_on_the_same_side(self):
        sides = {
            is_calibration_code(code) for code in ["S52", "S525", "S5252", "S52521"]
        }

        assert len(sides) == 1

    def test_it_splits_categories_roughly_in_half(self):
        categories = [
            f"{letter}{number:02d}" for letter in "ABCDEFGHIJ" for number in range(100)
        ]

        calibration_share = sum(map(is_calibration_code, categories)) / len(categories)

        assert calibration_share == pytest.approx(0.5, abs=0.05)


class TestDivergentSameCodes:
    def test_it_lists_shared_codes_whose_titles_fell_below_the_threshold(self):
        divergent = divergent_same_codes(matches)

        assert divergent["from_icd_code"].to_list() == ["A920"]

    def test_it_skips_shared_codes_without_a_title_score(self):
        unscored = pl.DataFrame(
            [("A923", "A923", False, "match_code", None)],
            schema=MATCH_COLUMNS,
            orient="row",
        )

        divergent = divergent_same_codes(pl.concat([matches, unscored]))

        assert divergent["from_icd_code"].to_list() == ["A920"]


class TestNearestCodesByEmbedding:
    def test_it_picks_the_target_code_with_the_highest_cosine_similarity(self):
        source = {"A925": np.array([1.0, 0.1]), "S525": np.array([0.0, 1.0])}
        target = {"A925": np.array([0.9, 0.0]), "S52": np.array([0.1, 1.0])}

        nearest = nearest_codes_by_embedding(source, target)

        predicted = dict(nearest.select("source_code", "predicted_code").iter_rows())
        expected = {"A925": "A925", "S525": "S52"}
        assert predicted == expected

    def test_it_leaves_chapters_and_blocks_out_of_both_sides(self):
        source = {"A925": np.array([1.0, 0.0]), "A92-A99": np.array([1.0, 0.0])}
        target = {
            "1": np.array([1.0, 0.0]),
            "A92-A99": np.array([1.0, 0.0]),
            "A92": np.array([0.8, 0.2]),
        }

        nearest = nearest_codes_by_embedding(source, target)

        predicted = dict(nearest.select("source_code", "predicted_code").iter_rows())
        expected = {"A925": "A92"}
        assert predicted == expected
