#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端自检：按 README 的步骤把插件装进一个干净 Hugo 站点，然后验证行为。

本地与 CI 都可运行：
    python .dev/check_plugin.py

它做的事，和用户完全一样：
1. 新建一个只有 hugo.yaml 与两篇文章的 git 仓库；
2. 把发布物 blogsclub-push.yml 复制进 .github/workflows/；
3. 从 YAML 里取出 run 段，用 bash 原样执行（模拟 GitHub Actions）；
4. 用本地假服务独立复算签名，验证入库 / 去重 / 基线保护。

不会访问真实 BlogsClub 接口，也不会用到任何真实凭证。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PLUGIN = ROOT / "blogsclub-push.yml"
PUSH_ID, PUSH_KEY = "TESTID", "TESTKEY"
SEEN: set[str] = set()
failures: list[str] = []


def fail(msg: str) -> None:
    failures.append(msg)
    print(f"  ✗ {msg}")


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


# --------------------------------------------------------------------------- #
# 假 BlogsClub：用服务端自己的实现重算签名，能拒绝对的就说明客户端签名是对的
# --------------------------------------------------------------------------- #

class FakeBC(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        auth = self.headers.get("Authorization", "")
        try:
            pid, ts, nonce, sig = auth.split(" ")[1].split(".")
        except (IndexError, ValueError):
            return self.reply(401, {"code": 0, "msg": "Authorization 格式错误"})

        canonical = "\n".join(["BC-PUSH-V2", pid, ts, nonce, "POST",
                               hashlib.sha256(body).hexdigest()])
        expect = hmac.new(PUSH_KEY.encode(), canonical.encode(),
                          hashlib.sha256).hexdigest()
        if pid != PUSH_ID or not hmac.compare_digest(sig, expect):
            return self.reply(401, {"code": 0, "msg": "签名校验失败"})
        if abs(time.time() - int(ts)) > 300:
            return self.reply(401, {"code": 0, "msg": "时间戳超出 5 分钟"})

        form = {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}
        link = form.get("link", "")
        if not link:
            return self.reply(400, {"code": 0, "msg": "缺少 link"})
        if link in SEEN:
            return self.reply(200, {
                "code": 1, "msg": "重复跳过", "inserted": 0, "skipped": 1,
                "rejected": 0, "remaining": 49,
                "details": [{"title": form.get("title"), "link": link,
                             "status": "skipped", "reason": "链接已存在"}]})
        SEEN.add(link)
        self.reply(200, {
            "code": 1, "msg": "新入库 1 篇", "inserted": 1, "skipped": 0,
            "rejected": 0, "remaining": 49,
            "details": [{"title": form.get("title"), "link": link,
                         "status": "inserted", "reason": "已入库，等待审核"}]})

    def reply(self, code, obj):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


# --------------------------------------------------------------------------- #
# 站点与执行
# --------------------------------------------------------------------------- #

HUGO = 'baseURL: "https://example.com/"\ntitle: 演练站点\npermalinks:\n  post: /p/:slug/\n'


def post(title: str, slug: str, date: str, extra: str = "") -> str:
    return (f"---\ntitle: {title}\ndescription: 摘要-{slug}\nurl: /p/{slug}\n"
            f"date: {date}\n{extra}---\n正文\n")


def git(repo: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, text=True,
                          capture_output=True).stdout.strip()


def build_site(base: Path) -> Path:
    site = base / "site"
    (site / "content/post").mkdir(parents=True)
    (site / "content/page").mkdir(parents=True)
    (site / ".github/workflows").mkdir(parents=True)
    (site / "hugo.yaml").write_text(HUGO, encoding="utf-8")

    (site / "content/post/old1.md").write_text(post("历史一", "old1", "2026-01-01"),
                                               encoding="utf-8")
    (site / "content/post/old2.md").write_text(post("历史二", "old2", "2026-01-02"),
                                               encoding="utf-8")
    (site / "content/page/about.md").write_text(post("关于", "about", "2026-01-01"),
                                                encoding="utf-8")
    # 用户视角：只复制发布物
    shutil.copy2(PLUGIN, site / ".github/workflows/blogsclub-push.yml")

    git(site, "init", "-q", "-b", "main")
    git(site, "config", "user.email", "t@example.com")
    git(site, "config", "user.name", "t")
    git(site, "add", "-A")
    git(site, "commit", "-qm", "站点 + 插件")
    return site


def commit(site: Path, name: str, content: str) -> str:
    (site / "content/post" / name).write_text(content, encoding="utf-8")
    git(site, "add", "-A")
    git(site, "commit", "-qm", name)
    return git(site, "rev-parse", "HEAD")


def step_env(site: Path, port: int, **extra) -> dict:
    env = dict(os.environ)
    env.update({
        "GITHUB_ACTIONS": "true",
        "GITHUB_WORKSPACE": str(site),
        "GITHUB_STEP_SUMMARY": str(site.parent / "summary.md"),
        "BLOGSCLUB_PUSH_ID": PUSH_ID,
        "BLOGSCLUB_PUSH_KEY": PUSH_KEY,
        "BLOGSCLUB_API_URL": f"http://127.0.0.1:{port}/openPush",
        "SECTION": "", "MODE": "", "ARTICLE": "", "LIMIT": "",
        "DRY_RUN": "", "BEFORE_SHA": "", "AFTER_SHA": "", "EVENT_NAME": "push",
    })
    env.update({k: str(v) for k, v in extra.items()})
    return env


def run_step(site: Path, port: int, **extra) -> subprocess.CompletedProcess:
    """从发布物里取出 run 段原样交给 bash —— 与 GitHub Actions 行为一致。"""
    doc = yaml.safe_load((site / ".github/workflows/blogsclub-push.yml")
                         .read_text(encoding="utf-8"))
    script = doc["jobs"]["push"]["steps"][-1]["run"]
    work = Path(tempfile.mkdtemp())
    sh = work / "step.sh"
    sh.write_text(script, encoding="utf-8", newline="\n")
    return subprocess.run(["bash", str(sh)], cwd=site, env=step_env(site, port, **extra),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def main() -> int:
    for tool in ("git", "hugo", "bash"):
        if not shutil.which(tool):
            print(f"缺少 {tool}，无法执行端到端自检")
            return 2

    server = HTTPServer(("127.0.0.1", 0), FakeBC)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    base = Path(tempfile.mkdtemp())
    try:
        print("准备一个只有站点与插件的仓库…")
        site = build_site(base)
        c1 = git(site, "rev-parse", "HEAD")
        c2 = commit(site, "new-a.md", post("新文章甲", "new-a", "2026-12-13"))
        commit(site, "draft-b.md", post("草稿乙", "draft-b", "2026-12-13",
                                        "draft: true\n"))
        commit(site, "future-c.md", post("未来丙", "future-c", "2099-01-01"))
        c4 = git(site, "rev-parse", "HEAD")

        print("\n[1] 正常增量：只推新增的正式文章")
        r = run_step(site, port, BEFORE_SHA=c1, AFTER_SHA=c4)
        text = r.stdout + r.stderr
        if r.returncode != 0:
            fail(f"退出码应为 0，实际 {r.returncode}\n{text[-1200:]}")
        for expect in ("content/post/new-a.md", "https://example.com/p/new-a/",
                       "inserted"):
            ok(f"输出包含 {expect}") if expect in text else fail(f"缺少 {expect}")
        for banned in ("content/post/old1.md", "content/page/about.md"):
            fail(f"不该出现 {banned}") if banned in text else ok(f"正确排除 {banned}")
        # 草稿与未来文章会出现在“跳过 ·”提示里（这是有用信息），但不能出现在汇总中
        summary = r.stdout.split("—— 汇总 ——")[-1]
        for skipped_file in ("draft-b.md", "future-c.md"):
            if skipped_file in summary:
                fail(f"{skipped_file} 被推送了")
            elif f"跳过 · content/post/{skipped_file}" in r.stdout:
                ok(f"{skipped_file} 已识别并跳过")
            else:
                ok(f"{skipped_file} 未进入推送")

        print("\n[2] 重复推送：应判为 skipped，而不是再次入库")
        r = run_step(site, port, MODE="single", EVENT_NAME="workflow_dispatch",
                     ARTICLE="content/post/new-a.md")
        ok("重复推送判为 skipped") if "skipped" in r.stdout and r.returncode == 0 \
            else fail(f"重复推送未判为 skipped：{r.stdout[-600:]}")

        print("\n[3] 基线保护：首次 push / 强制推送都不能推历史")
        for label, sha in (("全零 before", "0" * 40), ("不存在的 before", "deadbeef" * 5)):
            r = run_step(site, port, BEFORE_SHA=sha, AFTER_SHA=c4)
            no_push = "没有需要推送的文章" in r.stdout and r.returncode == 0
            ok(f"{label} 不推历史") if no_push else fail(f"{label} 推了历史：{r.stdout[-600:]}")

        print("\n[4] 文章目录自动识别，且不误推独立页面")
        r = run_step(site, port, MODE="all", LIMIT=10, DRY_RUN="true",
                     EVENT_NAME="workflow_dispatch")
        text = r.stdout
        ok("识别到 post 栏目") if "识别到文章栏目：post" in text else fail("未识别到 post 栏目")
        fail("把 content/page/about.md 当成文章") if "about.md" in text \
            else ok("未把独立页面当文章")

        print("\n[5] 发布物里没有凭证，且只读权限")
        doc = yaml.safe_load(PLUGIN.read_text(encoding="utf-8"))
        fail("permissions 不是 contents: read") if doc["permissions"] != {"contents": "read"} \
            else ok("权限仅为 contents: read")
        secrets_leak = any(x in PLUGIN.read_text(encoding="utf-8")
                           for x in (PUSH_ID, PUSH_KEY))
        fail("发布物中出现测试凭证") if secrets_leak else ok("发布物不含任何凭证")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print()
    if failures:
        print(f"自检失败 {len(failures)} 项：")
        for item in failures:
            print(f" - {item}")
        return 1
    print("端到端自检全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
