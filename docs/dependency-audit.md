# 依赖漏洞扫描报告（pip-audit）

- 生成时间（UTC）：`2026-12-29T07:57:34Z`
- 扫描对象：当前项目 `.venv` 已安装的依赖（共 91 个包）
- 扫描命令：`.venv\Scripts\python.exe scripts/dependency_audit.py`（内部调用 `python -m pip_audit --format json`）

## 结果

未发现已知漏洞（pip-audit 返回 0 条漏洞记录）。

## 口径与限制

- 依赖漏洞库来自 OSV/PyPI Advisory 等 pip-audit 数据源，扫描时需能访问漏洞数据库。
- 只扫描当前虚拟环境已安装包，不自动升级依赖、不修改锁文件；修复需人工评估兼容性后更新 `pyproject.toml` 并重跑测试。
- 未发现已知漏洞不等于没有漏洞；许可证与供应链来源仍需结合 `THIRD_PARTY_NOTICES.md` 人工复核。
