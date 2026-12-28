# FactoryRoster 2.0 本地核验 Excel 导入指南

用于将本地整理或人工核验的供应商 `.xlsx` 数据安全、幂等地导入 FactoryRoster 2.0 的 Supabase 数据库（`factories`、`factory_contacts`、`verification_records`）。

> 所有 `*.xlsx`、`*.xls`、`*.csv` 均已在 `.gitignore` 中忽略，请勿提交原始联系方式表格到 Git 仓库。

## 脚本位置

[import-verified-excel.py](file:///Users/wee/Desktop/FactoryRoster2.0/scripts/import-verified-excel.py)（仅依赖 Python 3 标准库，默认 `DRY-RUN` 不写数据库）。

## 常用命令

### 1. Dry-Run 预览与跨表比对（默认）

```bash
# 联系方式总表（默认读取「全部明细633家」，置信度 >= medium）并对比已核验工作簿
python3 scripts/import-verified-excel.py \
  --file "/Users/wee/Desktop/FactroyRoster/FactoryRoster-有中文名有地址-联系方式总表.xlsx" \
  --compare-with "/Users/wee/Desktop/FactroyRoster/已核验.xlsx"

# 已核验工作簿（默认读取「已核验」）
python3 scripts/import-verified-excel.py \
  --file "/Users/wee/Desktop/FactroyRoster/已核验.xlsx"

# 可选：允许从地址或英文公司名前缀推断缺失省市
python3 scripts/import-verified-excel.py \
  --file "/Users/wee/Desktop/FactroyRoster/已核验.xlsx" \
  --infer-location
```

### 2. 正式写入（需补齐 `.env.local` 中 2.0 项目的 `SUPABASE_SERVICE_ROLE_KEY`）

```bash
python3 scripts/import-verified-excel.py \
  --file "/Users/wee/Desktop/FactroyRoster/FactoryRoster-有中文名有地址-联系方式总表.xlsx" \
  --min-confidence medium \
  --apply
```

## 与 2.0 数据库约束的对齐规则

1. **10 大行业 + 68 组二级类目精确映射**：内置 `已核验.xlsx` 全部 `(industry_id, secondary_category_id)` 映射，并将跨行业错挂的 `(4, 302)` 自动修正为 `plastic-products-plastic-packaging`，满足 `factories_validate_category_pair` 触发器。
2. **字段与枚举严格合规**：
   - `supplier_type` / `supply_evidence_type` 成对校验，满足 `factories_supply_evidence_matches_supplier_type_check`；
   - `moq_level`、`supply_model`、`established_year`、邮箱格式、URL 规范化全量清洗；
   - 对 `已核验.xlsx` 中的模板占位中文名（如“广州市包装有限公司”、“深圳市科技公司”）自动置为 `NULL` 并记录在 `internal_notes`，避免污染前台真实企业名；
   - 联系方式总表缺失 `record_id` / `slug` 时留空交由数据库触发器 `private.populate_factory_system_fields()` 自动生成标准 `FR-YYYY-NNNNNN` 编号。
3. **三项核验与安全发布**：
   - 写入时**强制 `is_published = false, is_indexable = false`**；
   - 仅在 `verification_method` 和 `evidence_note` 均非空时将 `verification_records.status` 更新为 `verified`（触发器自动填写 `verified_at`）；
   - `factory_contacts` 默认 `is_locked = true`，付费解锁边界保持完整。
   - 导入完成后在 `/admin/factories` 完成最终人工复核，再切换发布与索引状态。
