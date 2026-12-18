# benchmarks

支撑架构决策的基准脚本与题集。

| 文件 | 说明 |
|---|---|
| `queries-13.json` | 13 题主评测集：单事实 / 规格 / 跨文档 / 对比 / 枚举 / 代码API / 芯片多跳 / 数据手册 |
| `synonym-queries.json` | 7 条同义/口语探针（文档里没有的字面说法） |
| `fts_bench.py` | FTS5 只读并发基准（对应 EVALUATION §5 的 2,594 QPS） |

## 注意

- `fts_bench.py` 硬编码了 SAG-Wiki sqlite 路径（`/home/m5stack/sag-wiki/data/sag.sqlite`），换环境需改 `DB`；
- 它是**裸 FTS5** 基准（bm25 + top5），不含完整检索逻辑和模型调用；
- 结果数据与环境见 `docs/EVALUATION.md`。原始逐题结果在内部归档，未放本仓库。
