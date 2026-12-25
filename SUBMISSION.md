# 提交说明：统计分析与结果解读

## 好任务

科研人员最常问的一句话是「两组有没有差异」，但真实交付里最容易出问题的不是公式，而是公式外面那一圈：缺失值被当成 0、异常值直接进均值、三组数据硬套两样本 t 检验、正态性和方差齐性从未检查、报告里只有 p 值没有效应量与区间、多重比较不校正、p=0.04 被写成「证明有效」。本题把这圈问题变成可执行的规则，让每个数字都能说清「怎么算的、为什么这么算」。

适用对象：手上有分组测量表、需要一份能写进报告或组会材料的统计结论的科研人员。不适用：实验设计、样本量估算、论文写作。

## 好作品

入口 `scripts/stats_analysis.py`，纯标准库实现，不依赖 scipy/statsmodels。

关键设计是把**方法选择外置成规则**，而不是让模型看着结果挑方法：
- 先算正态性启发式与 Brown–Forsythe 方差齐性，再进 `choose_test()` 查表得出方法；
- 选择理由逐条写入 `inference.method_reasons`，可复核；
- 组内方差为 0、样本不足、检验不可用时返回 `null` 并声明，**不硬造 t 或 p**。

统计口径保守：默认 Welch t（不合并方差），自由度用 Welch–Satterthwaite；同时给 Cohen's d 与 Hedges' g 小样本校正；给均值差 95%CI 与各组均值 95%CI；多对比给 Holm–Bonferroni 校正。

最关键的一处诚实设计：**校正前后结论可能相反时必须同时呈现**。本地样例里 control vs treated 未校正 p=0.0173 显著，Holm 校正后 p=0.0520 不显著，解释文字会明确写出这句话，并提示主结论应以校正后为准。这是基础 Agent 最容易漏掉的一环。

`scripts/mstats.py` 自带正则化不完全 beta（Numerical Recipes 连分数）、t 分布 CDF 与分位数、Mann–Whitney U（结校正+连续性校正）、Wilcoxon 符号秩，p 值可手算复核。

## 好效果

用本地合成样例实跑（三组、组间均值 100/99/92、n=24/22/24）：

- `status=ok`，`contract_coverage.missing=[]`，10 个契约字段齐全；
- 主比较按 `analysis_plan.primary_question` 解析为 control vs treated（不是按字母序默认取前两组）；
- Welch t：t 对应 df=44.48，p=0.01733，均值差 5.934，95%CI [1.098, 10.77]，Hedges' g=0.702；
- Holm 校正后 p=0.052，解释文字如实反映「校正后不再显著」；
- 缺失值、方差齐性、多重比较三条不确定性均写入 `uncertainty`。

**未做对照实验**：本题未与基础 Agent 做同条件并排对照，因此不声称任何增益分数。正态性用的是矩启发式，不是正式 Shapiro–Wilk，小样本下灵敏度有限，这一点已写进 `assumption_checks.normality.known_limitation`。
