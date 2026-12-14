import math
from dataclasses import dataclass, field
from unittest.mock import patch

import networkx as nx
import pytest

from oberbaum.experiments import match_codes


@dataclass
class StubGraph:
    """Minimal graph exposing what match_codes reads, built from (code, title, parent) rows."""

    version_name: str
    rows: list[tuple[str, str, str | None]]
    _graph: nx.DiGraph = field(default_factory=nx.DiGraph)

    def __post_init__(self):
        self._graph.add_node("root")
        for code, title, parent in self.rows:
            node_type = "block" if "-" in code else "code"
            self._graph.add_node(code, name=code, title=title, type=node_type)
            self._graph.add_edge(parent or "root", code)

    def get(self, node):
        return self._graph.nodes.get(node)


# Codes and titles from ICD-10-CM April 2025 (CDC tabular XML) and ICD-10 WHO 2019.
# S52.5 exists in both; S52.52 and S52.521 are US extensions below it.
# E08 exists only in ICD-10-CM, so neither it nor its child E08.3 has a WHO counterpart.
# C4A exists only in ICD-10-CM, under the block C43-C44 that both versions share.
who_graph = StubGraph(
    "icd-10-who",
    [
        ("S52", "Fracture of forearm", None),
        ("S525", "Fracture of lower end of radius", "S52"),
        ("C43-C44", "Melanoma and other malignant neoplasms of skin", None),
    ],
)
cm_graph = StubGraph(
    "icd-10-cm",
    [
        ("S52", "Fracture of forearm", None),
        ("S525", "Fracture of lower end of radius", "S52"),
        ("S5252", "Torus fracture of lower end of radius", "S525"),
        ("S52521", "Torus fracture of lower end of right radius", "S5252"),
        ("E08", "Diabetes mellitus due to underlying condition", None),
        (
            "E083",
            "Diabetes mellitus due to underlying condition with ophthalmic complications",
            "E08",
        ),
        ("C43-C44", "Melanoma and other malignant neoplasms of skin", None),
        ("C4A", "Merkel cell carcinoma", "C43-C44"),
    ],
)


def run_match(semantic_scores, max_uphill_levels=1):
    def score_for(from_version, to_version, icd_code, model, dimensions):
        return semantic_scores.get(icd_code)

    with patch("oberbaum.experiments.get_semantic_score_for_same_code", score_for):
        _, matches = match_codes(
            cm_graph,
            who_graph,
            "jinaai/jina-embeddings-v3",
            threshold=0.5,
            max_uphill_levels=max_uphill_levels,
        )
    return {match["from_icd_code"]: match for match in matches}


class TestUphillMatch:
    def test_it_maps_a_code_to_its_parent_when_the_parent_was_matched(self):
        matches = run_match({"S52": 0.9, "S525": 0.9})

        uphill = matches["S5252"]

        assert uphill["match_type"] == "uphill_match"
        assert uphill["to_icd_code"] == "S525"
        assert uphill["is_match"] is True

    def test_it_does_not_propagate_from_a_parent_that_failed_the_threshold(self):
        matches = run_match({"S52": 0.9, "S525": 0.2})

        child = matches["S5252"]

        assert child["match_type"] == "not_found"
        assert child["is_match"] is False

    def test_it_does_not_propagate_from_a_parent_that_was_not_found(self):
        matches = run_match({"S52": 0.9, "S525": 0.9})

        child = matches["E083"]

        assert child["match_type"] == "not_found"
        assert child["to_icd_code"] is None

    def test_it_does_not_chain_an_uphill_match_from_a_parent_resolved_by_uphill(self):
        matches = run_match({"S52": 0.9, "S525": 0.9})

        grandchild = matches["S52521"]

        assert grandchild["match_type"] == "not_found"

    def test_it_climbs_to_the_nearest_matched_ancestor_within_the_level_limit(self):
        matches = run_match({"S52": 0.9, "S525": 0.9}, max_uphill_levels=math.inf)

        grandchild = matches["S52521"]

        assert grandchild["match_type"] == "uphill_match"
        assert grandchild["to_icd_code"] == "S525"

    def test_it_does_not_climb_to_a_block(self):
        matches = run_match(
            {"S52": 0.9, "S525": 0.9, "C43-C44": 0.9}, max_uphill_levels=math.inf
        )

        category = matches["C4A"]

        assert category["match_type"] == "not_found"

    @pytest.mark.parametrize("max_uphill_levels", [0, 1])
    def test_it_stops_climbing_at_the_level_limit(self, max_uphill_levels):
        matches = run_match(
            {"S52": 0.9, "S525": 0.9}, max_uphill_levels=max_uphill_levels
        )

        grandchild = matches["S52521"]

        assert grandchild["match_type"] == "not_found"
