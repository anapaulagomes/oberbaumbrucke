import duckdb
import polars as pl
import pytest
from sentence_transformers import SentenceTransformer

from oberbaum.cli import get_graph
from oberbaum.embeddings import (
    create_embeddings_table_if_not_exists,
    get_connection,
    get_embedding_from_titles,
    load_embeddings,
    same_code_scores,
)
from oberbaum.models import STSModel


class TestGetEmbeddingFromTitles:
    def test_embedding_from_titles(self, subtests):
        model_metadata = STSModel(name="BAAI/bge-m3", dimensions=1024)
        model = SentenceTransformer(model_metadata.name, **model_metadata.args)
        versions = [
            ("cid-10-bra", "tests/fixtures/subgraph-cid-10-bra-B180.gml"),
            (
                "icd-10-who",
                "tests/fixtures/subgraph-icd-10-who-C570-include-children.gml",
            ),
            ("icd-10-gm", "tests/fixtures/subgraph-icd-10-gm-O47-include-children.gml"),
            ("icd-10-cm", "tests/fixtures/subgraph-icd-10-cm-W5522.gml"),
        ]

        for version_name, gml_filepath in versions:
            with subtests.test(version_name=version_name):
                graph = get_graph(version_name, gml_filepath=gml_filepath)
                codes_with_embeddings = get_embedding_from_titles(graph, model)

                for node, data in graph.all_nodes(data=True):
                    result = codes_with_embeddings.filter(pl.col("code").eq(node))
                    assert result.shape[0] == 1
                    assert result["version"].item() == graph.version_name
                    assert result["title"].item() == data["title"]

                    embeddings = result["embeddings"].item()
                    assert embeddings.shape[0] == model_metadata.dimensions
                    assert isinstance(embeddings.dtype, pl.Float64)


class TestLoadEmbeddings:
    def test_it_returns_the_vectors_of_one_version_and_model_keyed_by_code(
        self, tmp_path
    ):
        test_db = str(tmp_path / "test_embeddings.db")
        con = get_connection(writeable=True, db_name=test_db)
        create_embeddings_table_if_not_exists(con)
        con.executemany(
            "INSERT INTO icd_embeddings (version, icd_code, title, embedding, model) VALUES (?, ?, ?, ?, ?)",
            [
                ("icd-10-who", "A925", "Zika virus disease", [1.0, 0.0], "BAAI/bge-m3"),
                (
                    "icd-10-who",
                    "A920",
                    "Chikungunya virus disease",
                    [0.0, 1.0],
                    "BAAI/bge-m3",
                ),
                ("icd-10-cm", "A925", "Zika virus disease", [0.5, 0.5], "BAAI/bge-m3"),
                (
                    "icd-10-who",
                    "A925",
                    "Zika virus disease",
                    [0.3, 0.3],
                    "sentence-transformers/LaBSE",
                ),
            ],
        )
        con.close()

        embeddings = load_embeddings("icd-10-who", "BAAI/bge-m3", db_name=test_db)

        loaded = {code: vector.tolist() for code, vector in embeddings.items()}
        expected = {"A925": [1.0, 0.0], "A920": [0.0, 1.0]}
        assert loaded == expected


def store_rows(db_name, rows):
    con = get_connection(writeable=True, db_name=db_name)
    create_embeddings_table_if_not_exists(con)
    con.executemany(
        "INSERT INTO icd_embeddings (version, icd_code, title, embedding, model) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    con.close()


def duckdb_cosine_similarity(left, right):
    """Reference value from the DuckDB function the per-code query used."""
    return duckdb.execute(
        "SELECT array_cosine_similarity(?::FLOAT[3], ?::FLOAT[3])", [left, right]
    ).fetchone()[0]


# Codes and titles from ICD-10 WHO 2019 and ICD-10-CM April 2025: A92.0 and A92.5
# exist in both, E08 only in ICD-10-CM. The vectors are made up.
WHO_CHIKUNGUNYA = [0.2, 0.7, 0.1]
CM_CHIKUNGUNYA = [0.25, 0.6, 0.3]
WHO_ZIKA = [0.9, 0.1, 0.4]
CM_ZIKA = [0.1, 0.8, 0.5]
SCORE_ROWS = [
    ("icd-10-cm", "A920", "Chikungunya virus disease", CM_CHIKUNGUNYA, "BAAI/bge-m3"),
    ("icd-10-cm", "A925", "Zika virus disease", CM_ZIKA, "BAAI/bge-m3"),
    (
        "icd-10-cm",
        "E08",
        "Diabetes mellitus due to underlying condition",
        [0.3, 0.3, 0.3],
        "BAAI/bge-m3",
    ),
    ("icd-10-who", "A920", "Chikungunya virus disease", WHO_CHIKUNGUNYA, "BAAI/bge-m3"),
    ("icd-10-who", "A925", "Zika virus disease", WHO_ZIKA, "BAAI/bge-m3"),
]


class TestSameCodeScores:
    def test_it_matches_the_duckdb_cosine_similarity_of_each_shared_code(
        self, tmp_path
    ):
        test_db = str(tmp_path / "test_embeddings.db")
        store_rows(test_db, SCORE_ROWS)

        scores = same_code_scores(
            "icd-10-cm", "icd-10-who", "BAAI/bge-m3", db_name=test_db
        )

        expected = {
            "A920": pytest.approx(
                duckdb_cosine_similarity(CM_CHIKUNGUNYA, WHO_CHIKUNGUNYA), abs=1e-6
            ),
            "A925": pytest.approx(
                duckdb_cosine_similarity(CM_ZIKA, WHO_ZIKA), abs=1e-6
            ),
        }
        assert scores == expected

    def test_it_leaves_out_codes_missing_from_the_target_version(self, tmp_path):
        test_db = str(tmp_path / "test_embeddings.db")
        store_rows(test_db, SCORE_ROWS)

        scores = same_code_scores(
            "icd-10-cm", "icd-10-who", "BAAI/bge-m3", db_name=test_db
        )

        assert "E08" not in scores
