"""从可读源码生成独立插件；不向用户的博客写入任何脚本。"""
from pathlib import Path

root = Path(__file__).resolve().parent.parent
core = (root / ".dev" / "push_core.py").read_text(encoding="utf-8").replace("\r\n", "\n")
workflow = (root / ".dev" / "plugin.template.yml").read_text(encoding="utf-8")
(root / "blogsclub-push.yml").write_text(
    workflow.replace("{{PYTHON_CORE}}", "".join(
        "          " + line + "\n" for line in core.rstrip().splitlines()
    )),
    encoding="utf-8", newline="\n",
)
print("Generated blogsclub-push.yml")
