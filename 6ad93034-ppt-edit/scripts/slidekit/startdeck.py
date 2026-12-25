"""构造一份**真的有问题**的起始演示稿（start deck），供编辑流水线练手与自测。

这份 deck 刻意复刻了真实学术汇报里最常见的 6 类事故，每一条都能被
`slidekit.audit` 或 `editops` 检出来。它不是"随便生成一份正常 deck"，
因为那样就测不出编辑能力：

  E1 脱离母版：一处标题是裸文本框（不在占位符里），改主题不会跟着变
  E2 数字走样：正文写 "38.1%"，论文是 38% —— 印象式四舍五入
  E3 图注与数据不符：图注写的是 FIFO，曲线却标着 "Rate-aware"
  E4 伪造图：用一条自造曲线冒充论文 Fig. 3（图上没有任何原始数据）
  E5 溢出：一页塞了 9 条长 bullet，字号是写死的 18pt，必然出框
  E6 备注缺失/复述：一半页没有备注，另一半把正文抄进备注

生成后会被 `make_start_deck.py` 落盘，并在 `_selftest` 里做断言。
"""

from __future__ import annotations

import io

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Emu, Pt

EMU_PER_PT = 12700


def _pt(v: float) -> Emu:
    return Emu(int(round(v * EMU_PER_PT)))


def _fake_figure_bytes(kind: str = "curve") -> io.BytesIO:
    """自造假图：用来演示"图不是论文的"这种事故，绝不是可交付的做法。

    图上明确写 FAKE / ILLUSTRATIVE，避免被误当成真实数据。
    """
    from PIL import Image, ImageDraw

    W, H = 900, 500
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([60, 40, W - 40, H - 70], outline=(70, 78, 92), width=2)
    # 坐标轴
    d.line([60, H - 70, W - 40, H - 70], fill=(70, 78, 92), width=2)
    d.line([60, 40, 60, H - 70], fill=(70, 78, 92), width=2)
    # 一条"看起来像结果"的曲线（没有任何原始数据支撑）
    pts = []
    for i in range(0, 101):
        x = 60 + (W - 100) * i / 100.0
        import math

        y = H - 70 - (H - 140) * (1 - math.exp(-i / 26.0))
        pts.append((x, y))
    d.line(pts, fill=(31, 92, 178), width=4)
    d.text((90, 56), "Rate-aware (FAKE, no source data)", fill=(179, 69, 44))
    d.text((90, H - 56), "time (arbitrary units)", fill=(70, 78, 92))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def build_start_deck(deck_title: str = "A Rate-Aware Scheduling Heuristic",
                     lang: str = "zh") -> Presentation:
    """返回一份带 E1–E6 六类问题的起始演示稿。"""
    prs = Presentation()
    prs.slide_width, prs.slide_height = _pt(960), _pt(540)
    blank = prs.slide_layouts[6]

    def add_slide(use_blank: bool = True):
        return prs.slides.add_slide(blank) if use_blank else prs.slides.add_slide(
            prs.slide_layouts[1])

    def textbox(slide, x, y, w, h, text, size=18, bold=False, color="16213A"):
        tb = slide.shapes.add_textbox(_pt(x), _pt(y), _pt(w), _pt(h))
        tf = tb.text_frame
        tf.word_wrap = True
        r = tf.paragraphs[0].add_run()
        r.text = text
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = RGBColor.from_string(color)
        return tb

    # ---- S1 标题页（E1：标题是裸文本框，不在占位符里，换母版不跟随）
    s1 = add_slide()
    textbox(s1, 56, 170, 848, 70, deck_title, size=40, bold=True)
    textbox(s1, 56, 250, 848, 40,
            "自测用起始稿 · 含 6 类故意保留的问题 · 非真实汇报材料", size=16,
            color="6E7A8A")

    # ---- S2 研究问题（E6：备注是正文的复制）
    s2 = add_slide()
    textbox(s2, 48, 40, 864, 60, "研究问题：队列缺的不是容量，是时长信息", size=30,
            bold=True)
    textbox(s2, 48, 120, 864, 300,
            "· Batch simulation 作业的服务时长跨三个数量级\n"
            "· 按到达顺序调度，短作业排长作业后面，GPU 池空转\n"
            "· 我们要回答：能否用声明参数预测时长，从而改排程而不加卡",
            size=20)
    s2.notes_slide.notes_text_frame.text = (
        "· Batch simulation 作业的服务时长跨三个数量级。"
        "· 按到达顺序调度，短作业排长作业后面，GPU 池空转。"
        "· 我们要回答：能否用声明参数预测时长，从而改排程而不加卡")
    textbox(s2, 48, 470, 700, 30, f"{deck_title} / 1", size=11, color="6E7A8A")

    # ---- S3 方法（E5：9 条超长 bullet + 写死 18pt → 必然溢出）
    s3 = add_slide()
    textbox(s3, 48, 34, 864, 60, "方法：两队列 + 在线重训的速率回归器", size=28, bold=True)
    long_bullets = [
        "· 采集每个作业的声明参数与输入分辨率，作为回归器的两个输入特征",
        "· 用轻量回归器预测服务时长，不做任何与硬件相关的假设，也不依赖作业队列的历史长度",
        "· 调度器维护两个按预测速率排序的优先队列，先服务快队列，慢队列只在快队列空时出队",
        "· 不修改 GPU 池本身，不预占资源，不引入新的资源类型，也不改变作业的提交接口",
        "· 不假设已知未来到达，所有决策只依赖当前队列状态与预测值，因此可以做成在线策略",
        "· 回归器每完成 512 个作业在线重训一次，重训在 CPU 侧完成，不占用 GPU 池",
        "· 作业一旦开始执行就绝不抢占，避免引入检查点开销与公平性问题",
        "· 快队列出队阈值随近期预测误差自适应调整，误差大时自动退化为 FIFO 行为",
        "· 全部参数在论文附录给出，正文只保留与主线相关的三项：特征、队列、重训间隔",
    ]
    tb = slide_tf = s3.shapes.add_textbox(_pt(48), _pt(100), _pt(864), _pt(360)).text_frame
    slide_tf.word_wrap = True
    for i, b in enumerate(long_bullets):
        p = slide_tf.paragraphs[0] if i == 0 else slide_tf.add_paragraph()
        r = p.add_run()
        r.text = b
        r.font.size = Pt(18)  # 写死，不参与阶梯，溢出也不缩放
    textbox(s3, 48, 470, 700, 30, f"{deck_title} / 2", size=11, color="6E7A8A")

    # ---- S4 结果（E2 数字走样 + E3 图注不符 + E4 伪造图）
    s4 = add_slide()
    textbox(s4, 48, 34, 864, 60, "结果：p99 排队延迟下降 38.1%", size=30, bold=True)
    # E4：自造假图塞进版面
    pic = s4.shapes.add_picture(_fake_figure_bytes(), _pt(48), _pt(110),
                                _pt(560), _pt(260))
    textbox(s4, 630, 110, 282, 260,
            "· p99 从 4121 ms 降到 2555 ms\n"
            "· 平均吞吐从 61.4 到 60.1 jobs/min\n"
            "· 中位延迟基本不变",
            size=18)
    # E3：图注写 FIFO vs 本方法，但图里画的是自我标定的单曲线
    textbox(s4, 48, 380, 864, 40,
            "图 3：FIFO 与本方法的排队延迟分布对比（240 作业）", size=13,
            color="6E7A8A")
    # E2：这里把 38% 写成 38.1%，属于印象式四舍五入
    textbox(s4, 48, 470, 700, 30, f"{deck_title} / 3", size=11, color="6E7A8A")

    # ---- S5 限制（E6：没有备注）
    s5 = add_slide()
    textbox(s5, 48, 40, 864, 60, "限制与边界条件", size=30, bold=True)
    textbox(s5, 48, 120, 864, 300,
            "· 单一集群、单一模拟器，没有跨集群验证\n"
            "· 240 作业的窗口很短，日内效应观测不到\n"
            "· 未评估异构作业与多租户公平性\n"
            "· 结论依赖预测质量：误差 > 0.45 时增益只剩 6%",
            size=20)
    textbox(s5, 48, 470, 700, 30, f"{deck_title} / 4", size=11, color="6E7A8A")

    # ---- S6 结论（正常页，作为"改对了"的对照）
    s6 = ask = add_slide()
    textbox(s6, 48, 40, 864, 60, "三条可以带走的话", size=30, bold=True)
    textbox(s6, 48, 120, 864, 300,
            "1. 延迟损失主要来自排队顺序，不是容量\n"
            "2. 增益是有条件的：预测误差需低于 0.45\n"
            "3. 预测失效时退化为 FIFO，不会更差",
            size=20)
    s6.notes_slide.notes_text_frame.text = (
        "收尾时把三条按顺序复述一遍。第一条讲机制，第二条讲条件，第三条讲风险。"
        "如果有人追问样本量，转到限制页第 2 条。")
    textbox(s6, 48, 470, 700, 30, f"{deck_title} / 5", size=11, color="6E7A8A")
    return prs


if __name__ == "__main__":
    import sys
    from pathlib import Path

    out = Path(sys.argv[1] if len(sys.argv) > 1 else "start_deck.pptx")
    build_start_deck().save(str(out))
    print(f"written {out}")
