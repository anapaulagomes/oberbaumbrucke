import marimo

__generated_with = "0.17.2"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    import plotly.express as px
    import plotly.graph_objects as go
    import polars as pl

    from oberbaum.config import get_results_dir
    from oberbaum.evaluation import (
        AblationVariant,
        Outcome,
        build_reference,
        classify_predictions,
        divergent_same_codes,
        is_calibration_code,
        predictions_for,
        summarize_outcomes,
    )
    return (
        AblationVariant,
        Outcome,
        build_reference,
        classify_predictions,
        divergent_same_codes,
        get_results_dir,
        go,
        is_calibration_code,
        mo,
        pl,
        predictions_for,
        px,
        summarize_outcomes,
    )


@app.cell
def _(get_results_dir):
    from dotenv import load_dotenv

    load_dotenv()
    results_dir = get_results_dir("artifacts")
    results_dir
    return (results_dir,)


@app.cell
def _():
    import plotly.io as pio

    tableau20_hex = [
        '#1F77B4', '#AEC7E8', '#FF7F0E', '#FFBB78', '#2CA02C', '#98DF8A',
        '#D62728', '#FF9896', '#9467BD', '#C5B0D5', '#8C564B', '#C49C94',
        '#E377C2', '#F7B6D2', '#7F7F7F', '#C7C7C7', '#BCBD22', '#DBDB8D',
        '#17BECF', '#9EDAE5'
    ]

    pio.templates['plotly'].layout.colorway = tableau20_hex
    pio.templates.default = 'plotly'
    return


@app.cell
def _(pl, results_dir):
    df_matches = pl.read_csv(f"{results_dir}/*.csv").with_columns(
        pl.col("from_icd_code").str.len_chars().alias("code_length"),
    ).with_columns(
        pl.when(pl.col("code_length").is_in([1, 2]))
            .then(pl.lit("chapter"))
        .when(pl.col("from_icd_code").str.contains(r"[A-Z]\d{2}-[A-Z]\d{2}"))  # A00-A09
            .then(pl.lit("block"))
        .otherwise(pl.col("code_length")).alias("code_type")
    )
    df_matches
    return (df_matches,)


@app.cell
def _():
    code_type_order = ["chapter", "block", "3", "4",  "5", "6", "7"]
    return (code_type_order,)


@app.cell
def _(df_matches, pl):
    who_codes = df_matches.filter(pl.col("from_version").eq("icd-10-who"))["from_icd_code"].unique().to_list()
    who_codes
    return (who_codes,)


@app.cell
def _(df_matches, pl):
    _code_len_count = df_matches.filter(
        pl.col("from_version").eq("icd-10-who"),
        pl.col("threshold").eq(0.5),
        pl.col("model").eq("jinaai/jina-embeddings-v3")  # all thresholds and models will have the same numbers
    ).select(pl.col("code_type").value_counts()).unnest("code_type").to_dict()

    who_count_per_code_len = {cl: ct for cl, ct in zip(_code_len_count['code_type'], _code_len_count['count'])}
    return (who_count_per_code_len,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(
        r"""
    # Validation of our approach with OMOP vocabularies

    Notes:

    * ICD-10-GM/ICD-10-CM: chapters are not included in the OMOP voca, only from 3-7 length.
    * ICD-10-CM: the XML file didn't contain all 7-char codes available.
    """
    )
    return


@app.cell
def _():
    OMOP_NAMING_MAPPING = {
        "icd-10-who": "ICD10",
        "icd-10-cm": "ICD10CM",
        "icd-10-gm": "ICD10GM",
    }
    return (OMOP_NAMING_MAPPING,)


@app.cell
def _(OMOP_NAMING_MAPPING, build_reference, pl, who_codes):
    df_omop = pl.read_csv(
        "data/mappings/omop_mappings_select_cr_concept_id_1_c1_vocabulary_id_c1_concept_cod_202507061258.csv",
        new_columns=["concept_id", "vocabulary_id", "concept_code", "concept_name", "relationship_id", "concept_id_2", "vocabulary_id_2", "concept_code_2", "concept_name_2"],
    )
    who_code_set = set(who_codes)
    reference_by_version = {
        version: build_reference(df_omop, OMOP_NAMING_MAPPING[version], who_code_set)
        for version in ["icd-10-gm", "icd-10-cm"]
    }
    reference_by_version
    return reference_by_version, who_code_set


@app.cell
def _(pl, reference_by_version):
    reference_codes_per_source_code = pl.concat(
        reference.group_by("source_code").len().select(pl.lit(version).alias("version"), "len")
        for version, reference in reference_by_version.items()
    ).group_by("version", "len").len(name="source_codes").sort("version", "len")
    reference_codes_per_source_code
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(
        r"""
    ## Validation

    Each source code gets one outcome by comparing the predicted WHO code with the reference WHO codes:
    **exact** (predicted code is a reference code), **broader** (predicted code is an ancestor of a reference code),
    **incorrect**, **missed** (in the reference, no prediction), **unverifiable** (predicted, outside the reference)
    and **unmapped**. Precision and recall use the codes covered by the reference; coverage uses all codes.
    Strict metrics count broader as incorrect; hierarchy-aware metrics count it as correct.

    Codes are split by 3-character category into a calibration half, used to pick the threshold,
    and a test half, used to report the results.
    """
    )
    return


@app.cell
def _(df_matches, pl):
    def filter_matches_by(version, targeted_groups=None):
        codes_only = ["3", "4", "5", "6", "7"]
        return df_matches.filter(
            pl.col("from_version").eq(version),
            pl.col("to_version").eq("icd-10-who"),
            pl.col("code_type").is_in(targeted_groups or codes_only),
        )
    return (filter_matches_by,)


@app.cell
def _(filter_matches_by):
    matches_gm = filter_matches_by("icd-10-gm")
    matches_cm = filter_matches_by("icd-10-cm")
    return matches_cm, matches_gm


@app.cell
def _(classify_predictions, is_calibration_code, pl, predictions_for, who_code_set):
    def classify_run(run, variant, reference):
        predictions = predictions_for(run, variant, who_code_set)
        return classify_predictions(predictions, reference).with_columns(
            is_calibration=pl.col("source_code").map_elements(is_calibration_code, return_dtype=pl.Boolean)
        )
    return (classify_run,)


@app.cell
def _(summarize_outcomes):
    def summarize_splits(classified, labels):
        rows = []
        for split, is_calibration in [("calibration", True), ("test", False)]:
            subset = classified.filter(is_calibration=is_calibration)
            for hierarchy_aware in [True, False]:
                summary = summarize_outcomes(subset, hierarchy_aware=hierarchy_aware)
                rows.append({**labels, "split": split, "hierarchy_aware": hierarchy_aware, **summary})
        return rows
    return (summarize_splits,)


@app.cell
def _(AblationVariant, classify_run, pl, summarize_splits):
    def calculate_metrics_by(version, matches, reference):
        rows = []
        run_keys = ["model", "threshold", "max_uphill_levels"]
        for (model, threshold, max_uphill_levels), run in matches.group_by(run_keys):
            for variant in AblationVariant:
                labels = {
                    "version": version,
                    "model": model,
                    "threshold": threshold,
                    "max_uphill_levels": max_uphill_levels,
                    "variant": str(variant),
                }
                rows.extend(summarize_splits(classify_run(run, variant, reference), labels))
        return pl.DataFrame(rows)
    return (calculate_metrics_by,)


@app.cell
def _(calculate_metrics_by, matches_cm, matches_gm, pl, reference_by_version):
    metrics_gm = calculate_metrics_by("icd-10-gm", matches_gm, reference_by_version["icd-10-gm"])
    metrics_cm = calculate_metrics_by("icd-10-cm", matches_cm, reference_by_version["icd-10-cm"])
    metrics_gm_3_and_4 = calculate_metrics_by(
        "icd-10-gm", matches_gm.filter(pl.col("code_type").is_in(["3", "4"])), reference_by_version["icd-10-gm"]
    )
    metrics_cm_3_and_4 = calculate_metrics_by(
        "icd-10-cm", matches_cm.filter(pl.col("code_type").is_in(["3", "4"])), reference_by_version["icd-10-cm"]
    )
    return metrics_cm, metrics_cm_3_and_4, metrics_gm, metrics_gm_3_and_4


@app.cell
def _(AblationVariant, pl):
    def select_threshold_on_calibration(metrics_df):
        """Pick, per model, uphill setting and variant, the threshold with the best
        hierarchy-aware F1-score on the calibration half; report the test half.
        Variants that ignore the embeddings report no threshold."""
        group = ["version", "model", "max_uphill_levels", "variant"]
        threshold_free_variants = [AblationVariant.CODE_ONLY, AblationVariant.CODE_AND_HIERARCHY]
        best_on_calibration = (
            metrics_df.filter(split="calibration", hierarchy_aware=True)
            .sort("f1_score", "threshold", descending=[True, False])
            .group_by(group, maintain_order=True)
            .first()
            .select(*group, "threshold")
        )
        uses_threshold = ~pl.col("variant").is_in(threshold_free_variants)
        return (
            metrics_df.filter(split="test")
            .join(best_on_calibration, on=[*group, "threshold"])
            .with_columns(threshold=pl.when(uses_threshold).then(pl.col("threshold")))
        )
    return (select_threshold_on_calibration,)


@app.cell
def _(metrics_cm, metrics_cm_3_and_4, metrics_gm, metrics_gm_3_and_4, pl, select_threshold_on_calibration):
    test_results = pl.concat(
        select_threshold_on_calibration(metrics).with_columns(pl.lit(codes).alias("codes"))
        for metrics, codes in [
            (metrics_gm, "all"),
            (metrics_cm, "all"),
            (metrics_gm_3_and_4, "3 and 4"),
            (metrics_cm_3_and_4, "3 and 4"),
        ]
    )
    test_results.write_csv("validation_test_results.csv")
    test_results
    return (test_results,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""### Ablation (test half, jina-embeddings-v3, threshold chosen on the calibration half)""")
    return


@app.cell
def _(Outcome, pl, test_results):
    ablation_table = test_results.filter(
        pl.col("model").eq("jinaai/jina-embeddings-v3"),
    ).select(
        "version", "codes", "variant", "max_uphill_levels", "hierarchy_aware", "threshold",
        *[str(outcome) for outcome in Outcome],
        "precision", "precision_ci_low", "precision_ci_high",
        "recall", "recall_ci_low", "recall_ci_high",
        "f1_score", "coverage",
    ).sort("version", "codes", "hierarchy_aware", "variant", "max_uphill_levels")
    ablation_table.write_csv("ablation_test_results.csv")
    ablation_table
    return


@app.cell
def _(get_results_dir, pl):
    nearest_files = f"{get_results_dir()}/nearest/*.csv"
    nearest_matches = pl.read_csv(nearest_files)
    nearest_matches
    return (nearest_matches,)


@app.cell
def _(classify_predictions, is_calibration_code, nearest_matches, pl, reference_by_version, summarize_splits):
    def nearest_metrics(version):
        rows = []
        for (model,), run in nearest_matches.filter(from_version=version).group_by(["model"]):
            classified = classify_predictions(
                run.select("source_code", "predicted_code"), reference_by_version[version]
            ).with_columns(
                is_calibration=pl.col("source_code").map_elements(is_calibration_code, return_dtype=pl.Boolean)
            )
            labels = {"version": version, "model": model, "variant": "embedding"}
            rows.extend(summarize_splits(classified, labels))
        return pl.DataFrame(rows)

    embedding_only_results = pl.concat(nearest_metrics(version) for version in ["icd-10-gm", "icd-10-cm"])
    embedding_only_results.filter(split="test").write_csv("embedding_only_test_results.csv")
    embedding_only_results.filter(split="test")
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""### Same code, different meaning (codes below the semantic threshold)""")
    return


@app.cell
def _(divergent_same_codes, matches_cm, matches_gm, pl):
    _chosen_run = [pl.col("model").eq("jinaai/jina-embeddings-v3"), pl.col("threshold").eq(0.5), pl.col("max_uphill_levels").eq(1)]
    divergent_codes = pl.concat(
        divergent_same_codes(matches.filter(*_chosen_run)).select(
            "from_version", "from_icd_code", "from_title", "to_title", "title_score"
        )
        for matches in [matches_gm, matches_cm]
    )
    divergent_codes.write_csv("divergent_same_codes.csv")
    divergent_codes
    return


@app.cell
def _(models, px):
    def plot_precision_recall_f1(metrics_df, version):
        calibration = metrics_df.filter(
            split="calibration", hierarchy_aware=True, variant="code+embedding+hierarchy", max_uphill_levels=1
        ).sort("threshold")
        thresholds = calibration["threshold"].unique().to_list()
        _fig_thresh = px.line(
            calibration,
            x='threshold',
            y=['precision', 'recall', 'f1_score'],
            facet_col="model",
            width=1600,
            height=800,
            facet_col_wrap=3,
            category_orders={"model": models}
        )
        _fig_thresh.for_each_annotation(lambda a: a.update(text=a.text.split("=")[-1]))  # remove col= sign
        _fig_thresh.update_yaxes(showticklabels=True, showgrid=True, gridwidth=1, gridcolor='lightgrey')
        _fig_thresh.update_xaxes(showticklabels=True, showgrid=True, gridwidth=1, gridcolor='lightgrey')
        _fig_thresh.update_layout(
            plot_bgcolor='rgba(0,0,0,0)',  # remove plotly blue background
            xaxis={"tickmode": "array", "tickvals": thresholds},
            legend={"yanchor": "top", "y": 0.29, "xanchor": "right", "x": 0.89}
        )
        return _fig_thresh
    return (plot_precision_recall_f1,)


@app.cell
def _(Outcome, pl, who_count_per_code_len):
    def comparison(version, matches, classified):
        """Validated matches (exact or broader) per code type, and how many came from uphill."""
        _results = matches.select("from_icd_code", "code_type", "match_type").join(
            classified.select(pl.col("source_code").alias("from_icd_code"), "outcome"),
            on="from_icd_code",
        ).with_columns(is_validated=pl.col("outcome").is_in([Outcome.EXACT, Outcome.BROADER]))
        return _results.group_by("code_type").agg(
            total_from_version=pl.len(),
            correct_matches=pl.col("is_validated").sum(),
            uphill=(pl.col("is_validated") & pl.col("match_type").eq("uphill_match")).sum(),
        ).with_columns(
            total_to_version=pl.col("code_type").replace_strict(who_count_per_code_len, default=0)
        )
    return (comparison,)


@app.cell
def _(mo):
    mo.md(r"""### ICD-10-GM""")
    return


@app.cell
def _(AblationVariant, classify_run, comparison, matches_gm, pl, reference_by_version):
    _run = matches_gm.filter(
        pl.col("model").eq("jinaai/jina-embeddings-v3"), pl.col("threshold").eq(0.5), pl.col("max_uphill_levels").eq(1)
    )
    df_comparison_gm = comparison("icd-10-gm", _run, classify_run(_run, AblationVariant.FULL, reference_by_version["icd-10-gm"]))
    df_comparison_gm
    return (df_comparison_gm,)


@app.cell
def _(code_type_order, go, pl):
    def plot_comparison_with_texture(df_comparison, version):
        df_comparison = df_comparison.with_columns(
            match_base=pl.col("correct_matches") - pl.col("uphill")
        )

        fig = go.Figure()

        fig.add_trace(go.Bar(
            x=df_comparison["code_type"],
            y=df_comparison["total_from_version"],
            name=str(version).upper(),
            offsetgroup=0,  #position of the group
            # marker_color='#636EFA' # Plotly Blue
        ))

        fig.add_trace(go.Bar(
            x=df_comparison["code_type"],
            y=df_comparison["total_to_version"],
            name="ICD-10-WHO",
            offsetgroup=1,
            # marker_color='#EF553B' # Plotly Red
        ))

        fig.add_trace(go.Bar(
            x=df_comparison["code_type"],
            y=df_comparison["match_base"],
            name="Validated matches",
            offsetgroup=2,
            # marker_color='#00CC96' # Plotly Green
        ))

        fig.add_trace(go.Bar(
            x=df_comparison["code_type"],
            y=df_comparison["uphill"],
            name="Validated matches w/ uphill",
            offsetgroup=2, # Same group as match_base
            base=df_comparison["match_base"], # Stacks this bar on top of the base
            # marker_color='#00CC96', # Same color as the base
            marker_pattern_shape="/",
            showlegend=True
        ))
        fig.update_layout(
            font_size=25,
            width=1400,
            height=800,
            yaxis_type="log",
            barmode="group",
            plot_bgcolor='rgba(0,0,0,0)',
            legend={"yanchor": "top", "y": 1, "xanchor": "right", "x": 0.38, "bordercolor": "black", "borderwidth": 1}
        )
        fig.for_each_annotation(lambda a: a.update(text=a.text.upper()))  # remove col= sign

        fig.update_yaxes(zeroline=True, showgrid=True, gridwidth=1, gridcolor='lightgrey', title='Number of codes')
        fig.update_xaxes(zeroline=True, linewidth=1, linecolor='lightgrey', categoryorder='array', categoryarray=code_type_order)

        return fig
    return (plot_comparison_with_texture,)


@app.cell
def _(df_comparison_gm, plot_comparison_with_texture):
    _fig = plot_comparison_with_texture(df_comparison_gm, "icd-10-gm")
    _fig.write_image("comparison_code_type_icd-10-gm.pdf")
    _fig
    return


@app.cell
def _(df_matches):
    models = df_matches["model"].unique().sort()
    models
    return (models,)


@app.cell
def _(mo):
    mo.md("""**Precision, recall, and F1-score** by thresholds and models (calibration half)""")
    return


@app.cell
def _(metrics_gm, plot_precision_recall_f1):
    _fig = plot_precision_recall_f1(metrics_gm, "icd-10-gm")
    _fig.write_image("precision_recall_f1_icd-10-gm.pdf")
    _fig
    return


@app.cell
def _(metrics_gm_3_and_4, plot_precision_recall_f1):
    _fig = plot_precision_recall_f1(metrics_gm_3_and_4, "icd-10-gm")
    _fig.write_image("precision_recall_f1_icd-10-gm-3-and-4.pdf")
    _fig
    return


@app.cell
def _(mo):
    mo.md(r"""### ICD-10-CM""")
    return


@app.cell
def _(metrics_cm, plot_precision_recall_f1):
    _fig = plot_precision_recall_f1(metrics_cm, "icd-10-cm")
    _fig.write_image("precision_recall_f1_icd-10-cm.pdf")
    _fig
    return


@app.cell
def _(metrics_cm_3_and_4, plot_precision_recall_f1):
    _fig = plot_precision_recall_f1(metrics_cm_3_and_4, "icd-10-cm")
    _fig.write_image("precision_recall_f1_icd-10-cm-3-and-4.pdf")
    _fig
    return


@app.cell
def _(AblationVariant, classify_run, comparison, matches_cm, pl, reference_by_version):
    _run = matches_cm.filter(
        pl.col("model").eq("jinaai/jina-embeddings-v3"), pl.col("threshold").eq(0.5), pl.col("max_uphill_levels").eq(1)
    )
    df_comparison_cm = comparison("icd-10-cm", _run, classify_run(_run, AblationVariant.FULL, reference_by_version["icd-10-cm"]))
    df_comparison_cm
    return (df_comparison_cm,)


@app.cell
def _(df_comparison_cm, plot_comparison_with_texture):
    _fig = plot_comparison_with_texture(df_comparison_cm, "icd-10-cm")
    _fig.write_image("comparison_code_type_icd-10-cm.pdf")
    _fig
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(
        r"""
    # Validation with country mappings

    ## CID-10-BRA

    Negative Predictive Value (NPV)

    \[
    \text{Precision}_{\text{neg}} = \frac{TP_{\text{neg}}}{TP_{\text{neg}} + FP_{\text{neg}}}
    \]

    * **True Positive neg**: excluded by our approach and present in the excluded list
    * **False Positive neg**: included by our approach and present in the excluded list
    """
    )
    return


@app.cell
def _(pl):
    bra_df = pl.read_csv("data/mappings/cid-10-bra-removed.csv")
    bra_df
    return (bra_df,)


@app.cell
def _(bra_df):
    bra_codes = bra_df["code"].to_list()
    return (bra_codes,)


@app.cell
def _(mo):
    mo.md(
        r"""
    These matches are from the experiment of creating a graph from the removed nodes with the removed list provided by Ministry of Health of Brazil.
    Since the list provides the list of codes that were allegdly removed from the original version (ICD-10-WHO), it is expected that it has full adherence with the WHO version.
    """
    )
    return


@app.cell
def _(get_results_dir, pl):
    bra_matches = pl.read_csv(f"{get_results_dir()}/results-bra/*.csv").with_columns(
        pl.col("from_icd_code").str.len_chars().alias("code_length")
    )
    bra_matches
    return (bra_matches,)


@app.cell
def _(bra_matches, pl):
    bra_matches.filter(
        pl.col("from_title").ne("--- FOR VALIDATION PURPOSES ONLY ---"),
        pl.col("code_length").is_in([3, 4, 5]),  # do not include chapters or blocks
    )
    return


@app.cell
def _(bra_codes, bra_matches, pl):
    npv = {
        "model": [],
        "threshold": [],
        "version": [],
        "value": []
    }

    for (_model, _threshold), _filtered in bra_matches.group_by(["model", "threshold"]):
        _filter_by_model_threshold = _filtered.filter(
            pl.col("from_icd_code").is_in(bra_codes)
        )
        _true_positive_neg = _filter_by_model_threshold.filter(
            pl.col("is_match").eq(False),
        ).select(pl.len())
        _false_positive_neg = _filter_by_model_threshold.filter(
            pl.col("is_match").eq(True)
        ).select(pl.len())
        print(_model, _threshold, _filter_by_model_threshold.filter(pl.col("is_match").eq(True)).shape)

        _value = _true_positive_neg / (_true_positive_neg + _false_positive_neg)
        npv["model"].append(_model)
        npv["threshold"].append(_threshold)
        npv["version"].append("cid-10-bra")
        npv["value"].append(_value.item())
    metrics_br = pl.DataFrame(npv)
    metrics_br
    return (metrics_br,)


@app.cell
def _(bra_codes, bra_matches, pl):
    bra_matches.filter(
        pl.col("from_icd_code").is_in(bra_codes)
    )
    return


@app.cell
def _(metrics_br, px):
    _fig_thresh = px.line(
        metrics_br.sort("threshold"),
        x='threshold',
        y='value',
        title='Sensitivity by Thresholds and Models - CID-10-BRA',
        facet_col="model",
        width=1800,
        height=400
    )
    _fig_thresh
    return


if __name__ == "__main__":
    app.run()
