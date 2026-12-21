"""Compare independent fitted results; never pool observations or change the fit."""
import csv,json
from matplotlib.figure import Figure
from processing.polarization_tasks import draw_overlay_polar,draw_overlay_fit,draw_overlay_ellipse
from processing.figure_export import save_figure
from utils.windows_paths import disk

def paint_comparison(figures,rows,normalize):
    results=[r[3] for r in rows]
    for fig in figures:fig.clear()
    if len(results)<2:
        for fig in figures:
            ax=fig.add_subplot(111);ax.set_axis_off();ax.text(.5,.5,"请选择至少两个具有相同峰区间的实验类型",ha="center",transform=ax.transAxes)
        return
    draw_overlay_polar(figures[0],results,normalize_intensity=normalize)
    draw_overlay_fit(figures[1],results,normalize_intensity=normalize)
    draw_overlay_ellipse(figures[2],results)

def write_comparison(directory,rows,normalize,size):
    disk(directory).mkdir()
    figures=[Figure(figsize=size) for _ in range(3)]
    paint_comparison(figures,rows,normalize)
    with disk(directory/"绘图数据.csv").open("w",encoding="utf-8-sig",newline="") as fp:
        writer=csv.writer(fp);writer.writerow(["figure","artist","label","point","x","y"])
        for name,fig in zip(("polar","fit","ellipse"),figures):
            ax=fig.axes[0]
            for i,l in enumerate(ax.lines):
                for n,(x,y) in enumerate(zip(l.get_xdata(),l.get_ydata())):writer.writerow([name,"line",l.get_label(),n,x,y])
            for c in ax.collections:
                if hasattr(c,"get_offsets"):
                    for n,(x,y) in enumerate(c.get_offsets()):writer.writerow([name,"observed",c.get_label(),n,x,y])
            save_figure(fig,directory/(name+".png"),dpi=180)
    disk(directory/"comparison.json").write_text(json.dumps({"normalized":normalize,"scale":"per-result shared observed/fit maximum","series":[{"group":l,"version":v,"peak_index":i,"peak":list(r.peak_key[1:])} for l,v,i,r in rows]},ensure_ascii=False,indent=2),encoding="utf8")
