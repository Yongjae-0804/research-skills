"""Turn the joint-control CSV into a Korean, editable two-slide PowerPoint."""
import argparse
import csv
from pathlib import Path
from collections import defaultdict

from pptx import Presentation
from pptx.chart.data import XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE
from pptx.enum.text import MSO_ANCHOR
from pptx.util import Inches, Pt

INK = "18334A"
TEAL = "087F74"
ORANGE = "BA551D"
FONT = "Noto Sans CJK KR"
PAPER = "https://arxiv.org/abs/1801.00690"


def color(value):
    return RGBColor.from_string(value)


def label(slide, x, y, w, h, text, size, *, bold=False, ink=INK, url=None):
    frame = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)).text_frame
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    run = frame.paragraphs[0].add_run()
    run.text = text
    if url:
        run.hyperlink.address = url
    run.font.name, run.font.size, run.font.bold = FONT, Pt(size), bold
    run.font.color.rgb = color(ink)


def source_slide(deck):
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    label(slide, .65, .38, 12, .6, "연속 제어 알고리즘을 어떻게 비교할까?", 32, bold=True)
    label(slide, .68, 1.22, 12, .53, "Tassa 외 · DeepMind Control Suite · 2018", 19, ink=TEAL)
    sections = [
        ("연구 질문", "서로 다른 강화학습 알고리즘을 공통의 물리 제어 과제에서 어떻게 평가할까?"),
        ("논문의 접근", "저자들은 MuJoCo에서 실행되는 연속 제어 과제를 Python으로 구현하고 과제 구조를 표준화했다."),
        ("우리의 실험 질문", "한 관절이 같은 목표 각도에 도달할 때 미분 게인을 바꾸면 최대 초과량은 얼마나 달라질까?"),
    ]
    for i, (heading, body) in enumerate(sections):
        y = 2.1 + i * 1.35
        label(slide, .68, y, 2.7, .75, heading, 19, bold=True, ink=TEAL)
        label(slide, 3.45, y, 8.95, .85, body, 20)
    label(slide, .68, 6.74, 11.9, .4, "원문  ·  arXiv:1801.00690v1, PDF 1쪽 초록", 13, url=PAPER+"v1")
    slide.notes_slide.notes_text_frame.text = (
        "초록은 표준화된 과제 구조와 해석 가능한 보상을 설명한다. "
        "다음 장은 발표를 위해 직접 만든 1자유도 모델의 결과다. 원문 PDF 1쪽 및 그림 1 참조. " + PAPER + "v1")
    return slide


def experiment_slide(deck, groups, target):
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    label(slide, .65, .38, 12.1, .65, "미분 게인에 따른 단일 관절의 응답", 32, bold=True)
    label(slide, .68, 1.15, 12, .5, "직접 실행한 MuJoCo 실험  ·  목표 각도 0.50 rad  ·  비례 게인 2.0 N·m/rad", 17, ink=TEAL)
    data = XyChartData()
    peaks = []
    for kd, points in sorted(groups.items()):
        series = data.add_series(f"Kd = {kd:.2f}")
        for t, q in points[::10]:
            series.add_data_point(t, q)
        peaks.append((kd, 100 * max(0, max(q for _, q in points) - target) / target))
    goal = data.add_series("목표")
    goal.add_data_point(0, target)
    goal.add_data_point(2, target)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER_LINES_NO_MARKERS, Inches(.65),
                                    Inches(1.95), Inches(8.15), Inches(4.65), data).chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.font.name, chart.font.size = FONT, Pt(13)
    for series, line_color in zip(chart.series, (ORANGE, TEAL, "86929C")):
        series.format.line.color.rgb = color(line_color)
        series.format.line.width = Pt(2)
        series.marker.style = XL_MARKER_STYLE.NONE
    for axis, title in [(chart.category_axis, "시간 (s)"), (chart.value_axis, "관절 각도 (rad)")]:
        axis.has_title = True
        axis.axis_title.text_frame.text = title
        axis.minimum_scale = 0
    chart.category_axis.maximum_scale = 2
    label(slide, 9.1, 2.05, 3.5, .55, "목표 대비 최대 초과량", 18, bold=True)
    for i, (kd, peak) in enumerate(peaks):
        label(slide, 9.1, 2.9 + 1.12*i, 3.4, .40, f"Kd = {kd:.2f} N·m·s/rad", 14)
        label(slide, 9.1, 3.29 + 1.12*i, 3.4, .60, f"{peak:.1f}%", 28, bold=True, ink=TEAL)
    label(slide, .68, 6.73, 12.1, .4, "모델 arm.xml  ·  1 kg, 길이 0.4 m  ·  RK4, 2 ms 간격, 2초  ·  각 조건 1회", 13)
    slide.notes_slide.notes_text_frame.text = (
        "수직 축 주위로 수평 회전하는 관절을 정지 상태에서 시작했다. "
        "최대 초과량은 전체 표본의 최대 각도에서 목표 각도를 뺀 양의 부분을 목표 각도로 나눈 백분율이다. "
        "그래프는 20 ms마다 표시했고 수치는 2 ms 간격 전체 표본으로 계산했다. "
        "이 결과는 지정한 모형과 두 게인에 해당한다.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("pptx", type=Path)
    args = parser.parse_args()
    groups = defaultdict(list)
    with args.csv.open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            groups[float(row["kd_Nm_s_per_rad"])].append((float(row["time_s"]), float(row["angle_rad"])))
            if float(row["target_rad"]) != .5:
                parser.error("this example expects a 0.5 rad target")
    if set(groups) != {.1, .6} or any(len(rows) != 1001 for rows in groups.values()):
        parser.error("use the complete CSV from simulate.py")
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    source_slide(deck)
    experiment_slide(deck, groups, .5)
    with args.pptx.open("xb") as output:
        deck.save(output)


if __name__ == "__main__":
    main()
