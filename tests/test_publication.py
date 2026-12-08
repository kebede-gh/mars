from pathlib import Path
import pytest
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mars.app.tools.plot_layout import layout_issues, fit_layout
from mars.app.tools.publication import STYLE, pair
from mars.app.tools.integrity import implementation_manifest, analysis_manifest


def test_left_aligned_titles_cannot_hide_cross_panel_overlap():
    figure, axes = plt.subplots(1, 2, figsize=(10, 4))
    try:
        axes[0].set_title("(a) Distribution of matched role effects "*3, loc="left")
        axes[1].set_title("(b) Beneficial effects", loc="left")
        assert any("cross-panel" in issue for issue in layout_issues(figure))
    finally:
        plt.close(figure)


def test_outside_legends_and_figure_annotations_are_audited():
    figure, axes = plt.subplots(1, 2)
    try:
        axes[0].plot([0, 1], label="Legend outside")
        axes[0].legend(bbox_to_anchor=(-5, -5))
        figure.text(1.2, .5, "outside figure")
        issues = layout_issues(figure)
        assert any("legend outside" in issue for issue in issues)
        assert any("figure annotation outside" in issue for issue in issues)
    finally:
        plt.close(figure)


@pytest.mark.parametrize("extension", ["pdf", "png"])
def test_paired_publication_exports_use_reference_typography_and_real_bounds(tmp_path, extension):
    with plt.rc_context(STYLE):
        figure, axes = pair("(a) Required claim support", "(b) Matched contribution")
        axes[0].bar(["Episode", "Completion"], [.76, .92], color="#2B7F79")
        axes[1].barh(["ETH Analyst", "SOL Analyst"], [.23, .18], color="#C58B45")
        try:
            assert not fit_layout(figure)
            assert plt.rcParams["font.family"] == ["DejaVu Sans"]
            assert figure.axes[0].title.get_fontsize() == pytest.approx(25.)
            assert figure.axes[0].title.get_fontsize() == figure.axes[0].xaxis.label.get_fontsize()
            assert figure.axes[0]._left_title.get_fontweight() == "bold"
            target = tmp_path/("paired."+extension)
            figure.savefig(target, dpi=120, bbox_inches="tight")
            assert target.stat().st_size > 1000
        finally:
            plt.close(figure)


@pytest.mark.parametrize("scale", ["linear", "symlog"])
def test_cached_ticks_are_not_confused_with_drawn_clipping(scale):
    figure, axis = plt.subplots(figsize=(8, 6))
    try:
        axis.set_yscale(scale)
        axis.set_ylim(0, 103)
        axis.set_yticks([0, 20, 40, 60, 80, 100, 120])
        figure.tight_layout()
        assert not layout_issues(figure)
        axis.text(1.3, .5, "real clipping", transform=figure.transFigure)
        assert any("real clipping" in issue for issue in layout_issues(figure))
    finally:
        plt.close(figure)


def test_real_cross_panel_collisions_are_detected():
    figure, axes = plt.subplots(1, 2, figsize=(8, 4))
    try:
        axes[0].text(.5, .5, "left collision", transform=figure.transFigure)
        axes[1].text(.5, .5, "right collision", transform=figure.transFigure)
        assert any("cross-panel" in issue for issue in layout_issues(figure))
    finally:
        plt.close(figure)


def test_three_panel_audit_checks_nonadjacent_panels():
    figure, axes = plt.subplots(1, 3, figsize=(12, 4))
    try:
        axes[0].text(.5, .5, "first panel", transform=figure.transFigure)
        axes[2].text(.5, .5, "third panel", transform=figure.transFigure)
        assert any("first panel" in issue and "third panel" in issue for issue in layout_issues(figure))
    finally:
        plt.close(figure)


def test_presentation_and_analysis_have_separate_fingerprints(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    names = ["scripts/run_study.py", ".env.example", "pyproject.toml", "requirements.txt", "requirements-linux-py310.lock",
        "configs/predicates.json", "configs/inputs.json", "mars/app/graph/builder.py", "mars/app/tools/publication.py",
        "mars/app/tools/research_scoring.py", "mars/app/tools/statistics.py", "mars/app/tools/analysis.py",
        "mars/app/tools/reference_analysis.py", "mars/app/tools/metrics.py", "configs/analysis.json"]
    for name in names:
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("bound", encoding="utf-8")
    before = implementation_manifest()["implementation_fingerprint"]
    analysis_before = analysis_manifest()["analysis_fingerprint"]
    Path("mars/app/tools/publication.py").write_text("new typography", encoding="utf-8")
    assert implementation_manifest()["implementation_fingerprint"] == before
    Path("mars/app/tools/research_scoring.py").write_text("new scoring", encoding="utf-8")
    assert implementation_manifest()["implementation_fingerprint"] == before
    assert analysis_manifest()["analysis_fingerprint"] != analysis_before
    Path("mars/app/graph/builder.py").write_text("new execution", encoding="utf-8")
    assert implementation_manifest()["implementation_fingerprint"] != before
