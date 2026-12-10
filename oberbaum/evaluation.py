"""Evaluation of ICD-10 mappings against a reference built from OMOP vocabularies.

Each source code receives one Outcome by comparing the predicted WHO code with the
reference WHO codes reached through a shared SNOMED CT concept. Codes outside the
reference cannot be judged, so they only enter the coverage, never precision or recall.
"""

import hashlib
import math
from enum import StrEnum

import numpy as np
import polars as pl

WHO_VOCABULARY = "ICD10"
SHORTEST_CODE_LENGTH = 3
DIRECT_MATCH_TYPES = ["match_code", "match_code_and_description"]
Z_SCORE_95 = 1.96
SIMILARITY_BATCH_SIZE = 4096


class Outcome(StrEnum):
    """EXACT: the prediction is a reference code. BROADER: it is an ancestor of one.
    INCORRECT: it is neither. MISSED: a reference code got no prediction.
    UNVERIFIABLE: a prediction outside the reference. UNMAPPED: neither."""

    EXACT = "exact"
    BROADER = "broader"
    INCORRECT = "incorrect"
    MISSED = "missed"
    UNVERIFIABLE = "unverifiable"
    UNMAPPED = "unmapped"


class AblationVariant(StrEnum):
    CODE_ONLY = "code"
    CODE_AND_EMBEDDING = "code+embedding"
    CODE_AND_HIERARCHY = "code+hierarchy"
    FULL = "code+embedding+hierarchy"


def build_reference(
    omop_rows: pl.DataFrame, source_vocabulary: str, who_codes: set[str]
) -> pl.DataFrame:
    """Pair source and WHO codes that map to the same SNOMED CT concept (concept_code_2).

    A source code may reach several WHO codes; every pair is kept."""
    codes = omop_rows.with_columns(
        pl.col("concept_code").str.replace(".", "", literal=True)
    )
    source = codes.filter(pl.col("vocabulary_id") == source_vocabulary).select(
        pl.col("concept_code").alias("source_code"), "concept_code_2"
    )
    who = codes.filter(pl.col("vocabulary_id") == WHO_VOCABULARY).select(
        pl.col("concept_code").alias("reference_code"), "concept_code_2"
    )
    return (
        source.join(who, on="concept_code_2")
        .filter(pl.col("reference_code").is_in(who_codes))
        .select("source_code", "reference_code")
        .unique()
        .sort("source_code", "reference_code")
    )


def longest_who_prefix(code: str, who_codes: set[str]) -> str | None:
    """Return the code itself when WHO has it, else its longest prefix that WHO has."""
    prefixes = (code[:size] for size in range(len(code), SHORTEST_CODE_LENGTH - 1, -1))
    return next((prefix for prefix in prefixes if prefix in who_codes), None)


def predictions_for(
    matches: pl.DataFrame, variant: AblationVariant, who_codes: set[str]
) -> pl.DataFrame:
    """Derive the predicted WHO code of each source code under an ablation variant.

    The variants reuse a full run of match_codes: CODE_ONLY ignores the semantic
    threshold, CODE_AND_EMBEDDING drops uphill matches, CODE_AND_HIERARCHY ignores the
    embeddings and climbs the code prefixes, FULL keeps the validated matches."""
    is_direct_match = pl.col("match_type").is_in(DIRECT_MATCH_TYPES)
    is_validated_direct_match = pl.col("match_type") == "match_code_and_description"
    predicted_code_by_variant = {
        AblationVariant.CODE_ONLY: pl.when(is_direct_match).then(pl.col("to_icd_code")),
        AblationVariant.CODE_AND_EMBEDDING: pl.when(is_validated_direct_match).then(
            pl.col("to_icd_code")
        ),
        AblationVariant.CODE_AND_HIERARCHY: pl.col("from_icd_code").map_elements(
            lambda code: longest_who_prefix(code, who_codes), return_dtype=pl.String
        ),
        AblationVariant.FULL: pl.when(pl.col("is_match")).then(pl.col("to_icd_code")),
    }
    return matches.select(
        pl.col("from_icd_code").alias("source_code"),
        predicted_code_by_variant[variant].alias("predicted_code"),
    )


def classify_predictions(
    predictions: pl.DataFrame, reference: pl.DataFrame
) -> pl.DataFrame:
    """Add the Outcome of each source code to the predictions."""
    predicted = pl.col("predicted_code")
    reference_code = pl.col("reference_code")
    flags = (
        predictions.join(reference, on="source_code", how="left")
        .with_columns(
            is_exact=predicted == reference_code,
            is_broader=reference_code.str.starts_with(predicted)
            & (predicted != reference_code),
        )
        .group_by("source_code", maintain_order=True)
        .agg(
            predicted.first(),
            in_reference=reference_code.is_not_null().any(),
            is_exact=pl.col("is_exact").any(),
            is_broader=pl.col("is_broader").any(),
        )
    )
    outcome = (
        pl.when(~pl.col("in_reference") & predicted.is_null())
        .then(pl.lit(Outcome.UNMAPPED))
        .when(~pl.col("in_reference"))
        .then(pl.lit(Outcome.UNVERIFIABLE))
        .when(predicted.is_null())
        .then(pl.lit(Outcome.MISSED))
        .when(pl.col("is_exact"))
        .then(pl.lit(Outcome.EXACT))
        .when(pl.col("is_broader"))
        .then(pl.lit(Outcome.BROADER))
        .otherwise(pl.lit(Outcome.INCORRECT))
    )
    return flags.select("source_code", "predicted_code", outcome.alias("outcome"))


def ratio(part: int, whole: int) -> float:
    if whole == 0:
        return math.nan
    return part / whole


def harmonic_mean(first: float, second: float) -> float:
    total = first + second
    if total == 0:
        return 0.0
    return 2 * first * second / total


def wilson_interval(successes: int, trials: int) -> tuple[float, float]:
    """95% Wilson score interval for a binomial proportion."""
    if trials == 0:
        return math.nan, math.nan
    proportion = successes / trials
    z_squared = Z_SCORE_95**2
    denominator = 1 + z_squared / trials
    center = (proportion + z_squared / (2 * trials)) / denominator
    margin = (
        Z_SCORE_95
        * math.sqrt(
            proportion * (1 - proportion) / trials + z_squared / (4 * trials**2)
        )
        / denominator
    )
    return max(0.0, center - margin), min(1.0, center + margin)


def summarize_outcomes(
    classified: pl.DataFrame, hierarchy_aware: bool
) -> dict[str, int | float]:
    """Count the outcomes and compute precision, recall, F1-score and coverage.

    Precision and recall only use source codes covered by the reference. With
    hierarchy_aware, a broader (ancestor) prediction counts as correct; otherwise it
    counts as incorrect. Coverage is the share of all source codes with a prediction."""
    counted = dict(classified["outcome"].value_counts().iter_rows())
    counts = {outcome: counted.get(outcome, 0) for outcome in Outcome}
    broader_counted_as_correct = counts[Outcome.BROADER] if hierarchy_aware else 0
    correct = counts[Outcome.EXACT] + broader_counted_as_correct
    predicted_in_reference = (
        counts[Outcome.EXACT] + counts[Outcome.BROADER] + counts[Outcome.INCORRECT]
    )
    in_reference = predicted_in_reference + counts[Outcome.MISSED]
    predicted = predicted_in_reference + counts[Outcome.UNVERIFIABLE]
    precision = ratio(correct, predicted_in_reference)
    recall = ratio(correct, in_reference)
    precision_low, precision_high = wilson_interval(correct, predicted_in_reference)
    recall_low, recall_high = wilson_interval(correct, in_reference)
    return {
        **counts,
        "precision": precision,
        "precision_ci_low": precision_low,
        "precision_ci_high": precision_high,
        "recall": recall,
        "recall_ci_low": recall_low,
        "recall_ci_high": recall_high,
        "f1_score": harmonic_mean(precision, recall),
        "coverage": ratio(predicted, len(classified)),
    }


def is_calibration_code(code: str) -> bool:
    """Assign a code to the calibration half (True) or the test half (False).

    The split hashes the 3-character category, so a category and all its
    subcategories fall on the same side and the threshold never sees test codes."""
    category = code[:SHORTEST_CODE_LENGTH]
    digest = hashlib.sha256(category.encode("utf-8")).digest()
    return digest[0] % 2 == 0


def divergent_same_codes(matches: pl.DataFrame) -> pl.DataFrame:
    """Codes present in both versions whose titles fell below the semantic threshold:
    candidates for a shared code that carries a different meaning."""
    return matches.filter(
        pl.col("match_type") == "match_code", pl.col("title_score").is_not_null()
    ).sort("title_score")


def is_category_or_subcategory(code: str) -> bool:
    """Chapters have one- or two-character names and blocks are ranges like A00-A09."""
    return len(code) >= SHORTEST_CODE_LENGTH and "-" not in code


def nearest_codes_by_embedding(
    source: dict[str, np.ndarray], target: dict[str, np.ndarray]
) -> pl.DataFrame:
    """Map each source code to the target code with the most similar title embedding,
    ignoring the codes themselves (embedding-only baseline). Chapters and blocks are
    left out on both sides, as in the evaluation of the graph-based mappings."""
    target_codes = [code for code in target if is_category_or_subcategory(code)]
    target_matrix = normalize_rows(np.stack([target[code] for code in target_codes]))
    source_codes = [code for code in source if is_category_or_subcategory(code)]
    source_matrix = normalize_rows(np.stack([source[code] for code in source_codes]))
    predicted_codes = []
    scores = []
    for start in range(0, len(source_codes), SIMILARITY_BATCH_SIZE):
        batch = source_matrix[start : start + SIMILARITY_BATCH_SIZE]
        similarities = batch @ target_matrix.T
        best = similarities.argmax(axis=1)
        predicted_codes.extend(target_codes[index] for index in best)
        scores.extend(similarities[np.arange(len(best)), best].tolist())
    return pl.DataFrame(
        {
            "source_code": source_codes,
            "predicted_code": predicted_codes,
            "score": scores,
        }
    )


def normalize_rows(matrix: np.ndarray) -> np.ndarray:
    return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)
