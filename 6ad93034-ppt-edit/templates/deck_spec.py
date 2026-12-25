# =============================================================================
# 母版 / 版式 / 字号阶梯 / 色板  —— 纯文本规格（唯一真源）
# =============================================================================
# 为什么是文本规格而不是 .potx：
#   提交包只收文本文件（SKILL_CONTRACT.md §3 / §4），.pptx/.potx 属二进制，不能提交。
#   因此模板以「本规格 + code_templates.build_deck」形式交付；运行时由
#   slidekit.master 现场生成一个真实的 pptx 母版（含 slideMaster / 11 个 layout /
#   theme 字体与色板 / 页脚与页码占位符），再用它去承载每一页。
#   这样"母版继承关系"是真实存在的：每张 slide 的 part 里都有指向 slideLayout 的
#   关系，layout 又指向 slideMaster + theme。
# =============================================================================

# ------------------------------------------------------------------ 画布
#: 16:9，与主流学术会议/报告一致；单位 pt（1pt = 12700 EMU）
CANVAS = {
    "width_pt": 960.0,
    "height_pt": 540.0,
    "aspect": "16:9",
}

# ------------------------------------------------------------------ 版心
#: 所有内容型版式共用的版心（安全区）。刻意留出 46pt 底部页脚带。
MARGINS = {
    "left": 48.0,
    "right": 48.0,
    "top": 34.0,
    "bottom": 46.0,
    "gutter": 18.0,     # 多栏之间的间距
}

FOOTER = {
    "band_top_pt": 502.0,      # 页脚横线 y
    "band_height_pt": 38.0,
    "page_number_box": {"x": 858.0, "y": 508.0, "w": 54.0, "h": 22.0},
    "footer_text_box": {"x": 48.0, "y": 508.0, "w": 620.0, "h": 22.0},
}

TITLE = {
    "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0},
    "max_lines": 2,
    "accent_rule": {"x": 48.0, "y": 104.0, "w": 64.0, "h": 4.0},   # 标题下的强调短线
}

# ------------------------------------------------------------------ 字号阶梯
#: 5 级阶梯，比例约 1.26（接近 music/typographic scale），末两级用于注脚。
#: 规则：任何一段文字只能取阶梯里的值；下降只允许按档位下移，不允许任意小数。
FONT_LADDER = {
    "name": "V5-1.26",
    "size_pt": [44, 34, 26, 20, 15, 11],   # idx 0 最大
    "roles": {
        "deck_title": 0,      # 封面主标题
        "slide_claim": 1,     # 内页"主张"标题（一页一个主张）
        "section": 2,         # 章节过渡页
        "body": 3,            # 正文要点
        "sub": 4,             # 二级要点 / 图注
        "footnote": 5,        # 来源行 / 页脚
    },
    #: 角色相对 body 的偏移，用于 fit_font_size 在降档时保持层级比例不塌
    "role_offset": {
        "deck_title": -1, "slide_claim": 0, "section": 1,
        "body": 2, "sub": 3, "footnote": 4,
    },
    "min_readable_pt": 11.0,     # 低于此值判为"不可读"，必须拆页而不是压字号
}

#: 两栏以上时标题与正文允许的最多行数（超出即拆页，不缩字号）
CAPACITY = {
    "max_bullets_per_slide": 5,
    "max_bullets_two_col": 4,
    "max_words_per_bullet": 22,
    "max_title_chars": 46,       # 超过按"长标题"处理（缩档或拆行）
    "max_chars_per_body_line_16_9": 52,
}

# ------------------------------------------------------------------ 色板
#: 全部为 sRGB 十六进制；对比度按 WCAG 相对亮度计算（见 palette.contrast_ratio）
PALETTE = {
    "ink":        "#16213A",   # 主文字（近黑蓝）
    "ink_soft":   "#44506B",   # 次级文字
    "muted":      "#6E7A8A",   # 页脚/来源行
    "accent":     "#1F5CB2",   # 主题强调色（深蓝，印刷友好）
    "accent_alt": "#B3452C",   # 对照强调色（关键数字/警示）
    "rule":       "#C4CAD4",   # 分隔线
    "paper":      "#FFFFFF",   # 背景
    "tint":       "#E7EEF8",   # 强调色淡底（表格表头/图注底）
    "tint_alt":   "#FAF3EE",   # 对照色淡底
    "grid":       "#D8DEE7",
}

#: 中英文字体搭配：latin 走主题 major/minor 字体，CJK 走 ea 字体
FONT_PAIR = {
    "latin_major": "Calibri Light",
    "latin_minor": "Calibri",
    "cjk_major": "Microsoft YaHei",
    "cjk_minor": "Microsoft YaHei",
    #: 兜底：若运行环境缺字体，用这套（并写进 uncertainty）
    "cjk_fallback": ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC"],
    "latin_fallback": ["Calibri", "Arial", "Helvetica", "DejaVu Sans"],
}

# ------------------------------------------------------------------ theme 配色槽
#: 直接写进 theme1.xml 的 <a:clrScheme>，保证"主题色被继承"而不是逐形状硬编码
THEME_COLOR_SCHEME = {
    "dk1": "16213A",
    "lt1": "FFFFFF",
    "dk2": "44506B",
    "lt2": "F4F6FA",
    "accent1": "1F5CB2",
    "accent2": "B3452C",
    "accent3": "2E7D6B",
    "accent4": "8A6D3B",
    "accent5": "5B4B8A",
    "accent6": "6E7A8A",
    "hlink": "1F5CB2",
    "folHlink": "5B4B8A",
}

# ------------------------------------------------------------------ 版式表
#: 每个 layout：名字 / 关键占位符 / 用途。
#: placeholder type 取值来自 python-pptx PP_PLACEHOLDER（TITLE/CENTER_TITLE/BODY/OBJECT/
#: PICTURE/SLIDE_NUMBER/FOOTER/DATE/SUBTITLE）。
LAYOUT_SPECS = [
    {
        "name": "Cover",
        "use": "封面：题目 / 汇报人 / 场合 / 日期",
        "placeholders": [
            {"type": "CENTER_TITLE", "idx": 0, "role": "deck_title",
             "box": {"x": 96.0, "y": 150.0, "w": 768.0, "h": 132.0}},
            {"type": "SUBTITLE", "idx": 1, "role": "sub",
             "box": {"x": 96.0, "y": 300.0, "w": 768.0, "h": 96.0}},
        ],
        "decoration": ["cover_band"],
    },
    {
        "name": "Section",
        "use": "章节过渡：一句话交代这一段回答什么",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "section",
             "box": {"x": 96.0, "y": 200.0, "w": 768.0, "h": 84.0}},
            {"type": "BODY", "idx": 1, "role": "body",
             "box": {"x": 96.0, "y": 292.0, "w": 768.0, "h": 96.0}},
        ],
        "decoration": ["cover_band"],
    },
    {
        "name": "Claim",
        "use": "单主张页：一个结论 + 3~5 条支撑要点",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0}},
            {"type": "BODY", "idx": 1, "role": "body",
             "box": {"x": 48.0, "y": 126.0, "w": 864.0, "h": 366.0}},
        ],
        "decoration": ["title_rule", "footer"],
    },
    {
        "name": "ClaimFigure",
        "use": "主张 + 单张大图（图占主），图注在下方",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0}},
            {"type": "BODY", "idx": 1, "role": "sub",
             "box": {"x": 48.0, "y": 120.0, "w": 528.0, "h": 372.0}},
            {"type": "PICTURE", "idx": 2, "role": "figure",
             "box": {"x": 600.0, "y": 120.0, "w": 312.0, "h": 300.0}},
            {"type": "BODY", "idx": 3, "role": "footnote",
             "box": {"x": 600.0, "y": 428.0, "w": 312.0, "h": 64.0}},
        ],
        "decoration": ["title_rule", "footer"],
    },
    {
        "name": "TwoColumn",
        "use": "左右对照：方法 vs 结果 / 本文 vs 前人",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0}},
            {"type": "BODY", "idx": 1, "role": "body",
             "box": {"x": 48.0, "y": 126.0, "w": 423.0, "h": 366.0}},
            {"type": "BODY", "idx": 2, "role": "body",
             "box": {"x": 489.0, "y": 126.0, "w": 423.0, "h": 366.0}},
        ],
        "decoration": ["title_rule", "footer"],
    },
    {
        "name": "FullFigure",
        "use": "证据页：单张图/表几乎占满版心，图注与来源在页脚带",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 58.0}},
            # 图片框在 100..436，把 436..492 留给图注，避免图注压在图上
            {"type": "PICTURE", "idx": 1, "role": "figure",
             "box": {"x": 48.0, "y": 100.0, "w": 864.0, "h": 336.0}},
            {"type": "BODY", "idx": 2, "role": "footnote",
             "box": {"x": 48.0, "y": 440.0, "w": 864.0, "h": 52.0}},
        ],
        "decoration": ["footer"],
    },
    {
        "name": "Takeaway",
        "use": "结论页：3 条以内 take-away，字号放大",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0}},
            {"type": "BODY", "idx": 1, "role": "slide_claim",
             "box": {"x": 96.0, "y": 140.0, "w": 768.0, "h": 320.0}},
        ],
        "decoration": ["title_rule", "footer", "tint_panel"],
    },
    {
        "name": "Table",
        "use": "表格页：小型结果表，行数受限",
        "placeholders": [
            {"type": "TITLE", "idx": 0, "role": "slide_claim",
             "box": {"x": 48.0, "y": 34.0, "w": 864.0, "h": 66.0}},
            # type=TABLE 才会被 python-pptx 认成 TablePlaceholder（支持 insert_table）
            {"type": "TABLE", "idx": 1, "role": "table",
             "box": {"x": 48.0, "y": 126.0, "w": 864.0, "h": 330.0}},
            {"type": "BODY", "idx": 2, "role": "footnote",
             "box": {"x": 48.0, "y": 456.0, "w": 800.0, "h": 40.0}},
        ],
        "decoration": ["title_rule", "footer"],
    },
    {
        "name": "Blank",
        "use": "逃生舱：模板缺占位符时，用显式文本框按版心规则排布",
        "placeholders": [],
        "decoration": ["footer"],
    },
]

#: 页脚/页码占位符在所有内容型版式上的统一位置（批量一致性用同一组坐标）
GLOBAL_PLACEHOLDERS = [
    {"type": "SLIDE_NUMBER", "idx": 12, "role": "page_number",
     "box": {"x": 858.0, "y": 508.0, "w": 54.0, "h": 22.0}},
    {"type": "FOOTER", "idx": 11, "role": "footer",
     "box": {"x": 48.0, "y": 508.0, "w": 620.0, "h": 22.0}},
    {"type": "DATE", "idx": 10, "role": "date",
     "box": {"x": 700.0, "y": 508.0, "w": 150.0, "h": 22.0}},
]

# ------------------------------------------------------------------ 内容→版式 映射
#: 页角色 → 首选版式名；首选不可用时按 fallback 顺序降级
ROLE_TO_LAYOUT = {
    "cover":        {"layout": "Cover", "fallback": ["Section", "Claim", "Blank"]},
    "outline":      {"layout": "Claim", "fallback": ["TwoColumn", "Blank"]},
    "problem":      {"layout": "Claim", "fallback": ["TwoColumn", "Blank"]},
    "method":       {"layout": "TwoColumn", "fallback": ["Claim", "Blank"]},
    "method_fig":   {"layout": "ClaimFigure", "fallback": ["FullFigure", "Claim", "Blank"]},
    "result_fig":   {"layout": "FullFigure", "fallback": ["ClaimFigure", "Claim", "Blank"]},
    "result_table": {"layout": "Table", "fallback": ["FullFigure", "Claim", "Blank"]},
    "claim":        {"layout": "Claim", "fallback": ["TwoColumn", "Blank"]},
    "discussion":   {"layout": "TwoColumn", "fallback": ["Claim", "Blank"]},
    "limitation":   {"layout": "Claim", "fallback": ["TwoColumn", "Blank"]},
    "takeaway":     {"layout": "Takeaway", "fallback": ["Claim", "Blank"]},
    "section":      {"layout": "Section", "fallback": ["Claim", "Blank"]},
}

#: 版式里的语义槽位名（脚本按角色取槽，而不是硬编码形状下标）
SLOT_ROLES = {
    "title": "slide_claim",
    "claim": "slide_claim",
    "body": "body",
    "left": "body",
    "right": "body",
    "figure": "figure",
    "caption": "footnote",
    "source": "footnote",
    "table": "table",
}
