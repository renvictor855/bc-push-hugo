# 维护说明

`blogsclub-push.yml` 是唯一发布物。所有改动都在 `.dev/` 里完成，再重新生成。

```bash
python .dev/build_plugin.py       # 重新生成发布物
python -m unittest discover -s tests
python .dev/check_plugin.py       # 端到端自检（需 git、hugo、bash）
```

| 文件 | 说明 |
|---|---|
| `push_core.py` | Python 核心逻辑（可读版） |
| `plugin.template.yml` | 插件外壳，`{{PYTHON_CORE}}` 处嵌入核心逻辑 |
| `build_plugin.py` | 生成 `../blogsclub-push.yml` |
| `check_plugin.py` | 干净站点上按 README 安装并验证 |

注意：核心逻辑按 YAML 块标量缩进嵌入，生成脚本会统一加 10 个空格。heredoc 结束符必须顶格，否则 bash 无法识别。
