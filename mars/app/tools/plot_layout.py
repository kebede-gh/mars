from typing import Any
from itertools import combinations
from matplotlib.text import Text

def drawn_axis_texts(axis: Any) -> list[Any]:
    """Exclude cached tick labels that Matplotlib does not actually draw.

    A tick's Text can remain visible=True outside the view interval. The
    pinned Matplotlib renderer draws only Axis._update_ticks()'s returned
    ticks, including its scale-aware boundary handling. Use that same list
    for the audit without changing locators, view limits, or label visibility.
    Ordinary annotations and titles remain subject to the full bounds check.
    """
    if not axis.get_visible():
        return []
    tick_labels, drawn_labels, hidden_axis_texts = set(), set(), set()
    for component in (axis.xaxis, axis.yaxis):
        ticks_to_draw = component._update_ticks()
        tick_labels.update(id(label) for tick in (*component.majorTicks, *component.minorTicks)
                           for label in (tick.label1, tick.label2))
        if axis.axison and component.get_visible():
            drawn_labels.update(id(label) for tick in ticks_to_draw if tick.get_visible()
                                for label in (tick.label1, tick.label2) if label.get_visible())
        else:
            hidden_axis_texts.update((id(component.label), id(component.offsetText)))
    return [artist for artist in axis.findobj(Text)
            if artist.get_visible() and artist.get_text().strip()
            and id(artist) not in hidden_axis_texts
            and (id(artist) not in tick_labels or id(artist) in drawn_labels)]


def layout_issues(figure: Any) -> list[str]:
    """Check rendered text bounds and collisions across every panel pair."""
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    extent = figure.bbox
    issues = []
    artists_by_axis = []
    for index, axis in enumerate(figure.axes):
        texts = drawn_axis_texts(axis)
        artists_by_axis.append(texts)
        for artist in texts:
            box = artist.get_window_extent(renderer)
            if box.width and box.height and (box.x0 < extent.x0 - 1 or box.y0 < extent.y0 - 1
                                             or box.x1 > extent.x1 + 1 or box.y1 > extent.y1 + 1):
                issues.append(f"panel {index}: out-of-bounds text {artist.get_text()!r}")
    for legend in figure.legends:
        if not extent.contains(*legend.get_window_extent(renderer).get_points()[0]) or not extent.contains(*legend.get_window_extent(renderer).get_points()[1]):
            issues.append("figure legend outside canvas")
        for texts in artists_by_axis:
            for artist in texts:
                box = artist.get_window_extent(renderer)
                if box.width and box.height and box.overlaps(legend.get_window_extent(renderer)):
                    issues.append(f"figure legend overlaps panel text: {artist.get_text()!r}")
    # Axis legends and figure-level annotations are not children of the other
    # panel. Check their real rendered bounds as well as ordinary axis text.
    for index, axis in enumerate(figure.axes):
        legend = axis.get_legend()
        if legend is not None and legend.get_visible():
            box = legend.get_window_extent(renderer)
            if box.x0 < extent.x0-1 or box.y0 < extent.y0-1 or box.x1 > extent.x1+1 or box.y1 > extent.y1+1:
                issues.append(f"panel {index}: legend outside canvas")
    for artist in figure.texts:
        if artist.get_visible() and artist.get_text().strip():
            box = artist.get_window_extent(renderer)
            if box.x0 < extent.x0-1 or box.y0 < extent.y0-1 or box.x1 > extent.x1+1 or box.y1 > extent.y1+1:
                issues.append(f"figure annotation outside canvas: {artist.get_text()!r}")
    for first, second in combinations(range(len(artists_by_axis)), 2):
        for left in artists_by_axis[first]:
            for right in artists_by_axis[second]:
                a, b = left.get_window_extent(renderer), right.get_window_extent(renderer)
                if a.width and b.width and a.overlaps(b):
                    issues.append(f"cross-panel text overlap: {left.get_text()!r} / {right.get_text()!r}")
    # Labels and titles must also stay out of another panel's data rectangle.
    for index, texts in enumerate(artists_by_axis):
        for other, neighbour in enumerate(figure.axes):
            if other == index:
                continue
            for artist in texts:
                box = artist.get_window_extent(renderer)
                if box.width and box.height and box.overlaps(neighbour.bbox):
                    issues.append(f"cross-panel text intrusion: {artist.get_text()!r}")
    legends = [*figure.legends, *(axis.get_legend() for axis in figure.axes if axis.get_legend() is not None)]
    for i, legend in enumerate(legends):
        box = legend.get_window_extent(renderer)
        if any(box.overlaps(other.get_window_extent(renderer)) for other in legends[i+1:]):
            issues.append("overlapping legends")
    return sorted(set(issues))


def fit_layout(figure: Any) -> list[str]:
    """Give long labels more room without shrinking the publication fonts."""
    for attempt in range(8):
        issues = layout_issues(figure)
        if not issues or attempt == 7:
            return issues
        width, height = figure.get_size_inches()
        figure.set_size_inches(width + 1., height + .18)
        engine = figure.get_layout_engine()
        if engine is not None:
            engine.set(w_pad=.12, h_pad=.12, wspace=.14 + .03 * attempt, hspace=.03)
    return issues


