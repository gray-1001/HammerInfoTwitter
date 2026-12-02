# pricing_tool — 价格模块（从核心剥离，冻结参考）

**状态：已从核心架构剥离，暂时不参与任何自动化。**
这里保存的是 2026-12-02 之前的价格模块完整实现，供以后做「专门的价格爬取工具」时参考或复用。

---

## 目录

```
pricing_tool/
  pricing/            原 src/infotwitter/pricing（9 个模块，1559 行）
    common.py         渠道/货币/价格合法性等公共定义
    money.py          汇率与价格格式化
    summary.py        槽 5 摘要、覆盖度、涨跌、轮换
    overseas.py       海外价模型与落库
    importers.py      GW 调价表 Excel / 人工 CSV 导入
    classify.py       商品线/品类归类
    glossary.py       中英文品名对照
    cn.py             国内价相关
    __init__.py       对外导出
  price_sources.py    淘宝/闲鱼持久化登录态采集（浏览器 profile）
  scripts/            9 个抓取与加工脚本（约 1,500 行）
    crawl_overseas_catalog.py   Element Games 全站分类页
    crawl_product_details.py    商品详情（描述/件数/库存/货号）
    fill_catalog_codes.py       回填货号
    import_new_products.py      新品进商品主表
    import_catalog_books.py     小说目录导入
    match_catalog.py            目录 → 商品匹配 + 写价格点
    translate_products.py       商品名翻译
    import_gw_cn.py             国内价目表导入（放表即导入）
    weekly_price_update.py      每周一编排（六步）
  tests/              6 个价格相关测试（约 60 个用例）
```

## 为什么剥离

1. **抓取不稳定**：Element Games 限流频繁，11-23 那次 841 页失败 543 页；
2. **国内抓不了**：GW 中国店 `warhammer.com/zh-CN` 前置 AWS WAF 验证码（202 + challenge 页），
   国内独立域名全部失效，只能靠人工导出价目表；
3. **实际收益低**：11-23 与 12-02 两次全量对比，1531 个商品里只有 1 个变价（0.1%）；
4. **维护成本高**：3,984 行代码只为日报里占 1 个槽位，且经常是最先出问题的那块。

## 注意：这里的代码**不能直接运行**

抽出来时保留了原始 import（`from ..db import ...`、`from infotwitter.pricing import ...`），
因为它们依赖核心的 `infotwitter.db` / `infotwitter.config`。要做成独立工具时，需要：

1. 把 `pricing/` 里 `from ..db` / `from ..config` 改成目标工具的路径；
2. 脚本里的 `sys.path.insert(0, ROOT/"src")` 与 `from infotwitter.pricing import ...`
   改成指向本目录的 `pricing/`；
3. 数据库表（`products` / `price_points` / `overseas_catalog` / `price_runs`）的
   DDL 仍在核心 `src/infotwitter/schema.sql` 里，建库时可直接复用，或复制到新工具。

## 数据库现状

剥离只删代码，**不删数据**。当前库里仍保留：

| 表 | 行数（2026-12-02） |
|---|---|
| products | 2,334 |
| price_points | 9,026 |
| overseas_catalog | 5,938 |
| price_runs | 16 |

以后做新工具时，可以直接连这个库继续用，也可以导出后迁走。
