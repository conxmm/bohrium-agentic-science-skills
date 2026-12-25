"""slidekit — 学术 PPT 生成 / 适配 / 校验的自包含工具层。

设计原则（与 SKILL_CONTRACT.md 一致）：
1. 只用纯 Python 标准库 + python-pptx + Pillow（+ 可选 numpy）。**不依赖 matplotlib**：
   所有图形预览与图表基线都由 pillow_draw 现场绘制，保证在最小运行时里也能跑。
2. 所有"能力探测"都要真实执行（能不能找到 LibreOffice / office-renderer），
   探到才用，探不到就必须在 uncertainty 里声明是近似预览。
3. 每个模块可以被单独 import 与单独测试，便于复用到新案例。
"""

__version__ = "1.0.0"
