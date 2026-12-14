import polars as pl
import pytest
from typer.testing import CliRunner

from oberbaum.cli import app, get_graph
from oberbaum.embeddings import create_embeddings_table_if_not_exists, get_connection
from oberbaum.graphs.base import ICDGraph
from oberbaum.graphs.brazil import CID10Graph
from oberbaum.graphs.germany import ICD10GMGraph
from oberbaum.graphs.usa import ICD10CMGraph
from oberbaum.graphs.who import WHOICDGraph


class TestGetGraph:
    @pytest.mark.parametrize(
        "version, expected_class, file_dir",
        [
            ("icd-10-who", WHOICDGraph, "icd10_who_file_dir"),
            ("cid-10-bra", CID10Graph, "cid10_bra_file_dir"),
            ("icd-10-gm", ICD10GMGraph, "icd10_gm_file_dir"),
            ("icd-10-cm", ICD10CMGraph, "real_icd10_cm_file_dir"),
        ],
    )
    def test_get_graph_by_name(self, version, expected_class, file_dir, request):
        file_dir = request.getfixturevalue(file_dir)
        graph = get_graph(version, file_dir)

        assert isinstance(graph, ICDGraph)
        assert isinstance(graph, expected_class)
        assert graph.version_name == version

    def test_graph_class_from_graph_file(self):
        graph = get_graph(
            "cid-10-bra", gml_filepath="tests/fixtures/subgraph-cid-10-bra-B180.gml"
        )
        assert isinstance(graph, CID10Graph)


class TestNearestCommand:
    def test_it_exports_the_most_similar_who_code_for_each_source_code(self, tmp_path):
        # titles from ICD-10-CM April 2025 and ICD-10 WHO 2019; vectors are illustrative
        test_db = str(tmp_path / "test_embeddings.db")
        con = get_connection(writeable=True, db_name=test_db)
        create_embeddings_table_if_not_exists(con)
        con.executemany(
            "INSERT INTO icd_embeddings (version, icd_code, title, embedding, model) VALUES (?, ?, ?, ?, ?)",
            [
                ("icd-10-who", "A925", "Zika virus disease", [1.0, 0.0], "BAAI/bge-m3"),
                (
                    "icd-10-who",
                    "S525",
                    "Fracture of lower end of radius",
                    [0.0, 1.0],
                    "BAAI/bge-m3",
                ),
                ("icd-10-cm", "A925", "Zika virus disease", [0.9, 0.1], "BAAI/bge-m3"),
                (
                    "icd-10-cm",
                    "S5252",
                    "Torus fracture of lower end of radius",
                    [0.2, 0.8],
                    "BAAI/bge-m3",
                ),
            ],
        )
        con.close()
        arguments = [
            "graph",
            "nearest",
            "icd-10-cm",
            str(tmp_path),
            "--chosen-model",
            "BAAI/bge-m3",
            "--db-name",
            test_db,
        ]

        result = CliRunner().invoke(app, arguments)

        assert result.exit_code == 0, result.output
        exported = pl.read_csv(tmp_path / "icd-10-cm___icd-10-who__bge-m3.csv")
        predicted = dict(exported.select("source_code", "predicted_code").iter_rows())
        expected = {"A925": "A925", "S5252": "S525"}
        assert predicted == expected

    def test_it_fails_when_no_embeddings_are_stored(self, tmp_path):
        test_db = str(tmp_path / "test_embeddings.db")
        con = get_connection(writeable=True, db_name=test_db)
        create_embeddings_table_if_not_exists(con)
        con.close()
        arguments = [
            "graph",
            "nearest",
            "icd-10-cm",
            str(tmp_path),
            "--chosen-model",
            "BAAI/bge-m3",
            "--db-name",
            test_db,
        ]

        result = CliRunner().invoke(app, arguments)

        assert result.exit_code == 1
        assert "No embeddings stored" in result.output
