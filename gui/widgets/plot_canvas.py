"""Draw interactive Matplotlib figures only once Qt gives them usable geometry."""
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as QtCanvas
from matplotlib.layout_engine import ConstrainedLayoutEngine


class FigureCanvasQTAgg(QtCanvas):
    def __init__(self, figure, *, fit_plot_legend=False):
        self.fit_plot_legend = fit_plot_legend
        if isinstance(figure.get_layout_engine(), ConstrainedLayoutEngine):
            # A user matplotlibrc can enable this even for Figure() calls.
            # Interactive canvases use tight layout at usable sizes instead.
            figure.set_layout_engine("tight")
        super().__init__(figure)

    def showEvent(self, event):
        super().showEvent(event)
        self.draw_idle()

    def _fit_legend(self):
        # Only the interactive free-plot canvas adapts oversized legends.
        # Keep the full text and restore the configured font sizes on widening.
        renderer = self.get_renderer()
        available = self.width() * self.device_pixel_ratio - 12
        for axis in self.figure.axes:
            legend = axis.get_legend()
            if legend is None:
                continue
            texts = legend.get_texts()
            originals = getattr(legend, "_caipu_preview_font_sizes", None)
            if originals is None:
                originals = tuple(text.get_fontsize() for text in texts)
                legend._caipu_preview_font_sizes = originals
            for text, size in zip(texts, originals):
                if text.get_fontsize() != size:
                    text.set_fontsize(size)
            outside_polar = hasattr(legend, "_caipu_polar_labels")
            if outside_polar:
                from processing.plot_render import fit_polar_legend
            # A multi-line outside key must not consume nearly all of a small
            # polar viewport. Adapt the preview only, never the export size.
            for _ in range(4 if outside_polar else 3):
                if outside_polar:
                    fit_polar_legend(legend, self.figure.get_figwidth())
                bounds = legend.get_window_extent(renderer)
                if available <= 0 or bounds.width <= 0 or bounds.height <= 0:
                    break
                ratio = available / bounds.width
                if outside_polar:
                    ratio = min(ratio, self.height() * self.device_pixel_ratio * .34 / bounds.height)
                if ratio >= 1 or all(text.get_fontsize() <= 6 for text in texts):
                    break
                for text in texts:
                    text.set_fontsize(max(6, text.get_fontsize() * ratio))

    def draw(self):
        if not self.isVisible() or self.window().isMinimized() or self.width() < 2 or self.height() < 2:
            return
        if self.fit_plot_legend:
            self._fit_legend()
        engine = self.figure.get_layout_engine()
        minimum_height = 195 if self.fit_plot_legend else 225
        if engine is None or (self.width() >= 380 and self.height() >= minimum_height):
            return super().draw()

        # Tight layout can also exhaust a transient small viewport. Apply
        # conservative relative margins until Qt allocates its normal size.
        # A disabled constrained engine keeps its incompatible placeholder.
        # Switch through an adjustment-compatible engine before disabling it.
        self.figure.set_layout_engine("tight")
        self.figure.set_layout_engine("none")
        try:
            top = .91
            if self.fit_plot_legend:
                # In this transient tiny viewport the normal layout engine is
                # suspended. Reserve the real outside polar key's height too;
                # font shrinking alone doesn't move its anchor inside the canvas.
                renderer = self.get_renderer()
                for ax in self.figure.axes:
                    legend = ax.get_legend()
                    if legend is not None and hasattr(legend, "_caipu_polar_labels"):
                        fraction = legend.get_window_extent(renderer).height / max(1, self.figure.bbox.height)
                        top = min(top, max(.44, .85 - fraction))
            self.figure.subplots_adjust(left=.17, right=.96, bottom=.31 if self.fit_plot_legend else .25, top=top)
            return super().draw()
        finally:
            self.figure.set_layout_engine(engine)
