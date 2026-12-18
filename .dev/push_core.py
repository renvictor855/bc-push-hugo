#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BlogsClub 主动推送（BC-PUSH-V2）· Hugo 专用

标题、链接、日期一律取自 `hugo list all` —— 也就是 Hugo 自己算出来的真实结果，
不做任何 slug 猜测，因此无论你用 :slug、:year/:month/:title 还是自定义 url，
推出去的链接都和访客点开的完全一致。

只依赖 Python 3 标准库，不需要 pip install、不需要 package.json。

环境变量（不接受命令行参数，避免进入 shell 历史与进程列表）：
    BLOGSCLUB_PUSH_ID    必填
    BLOGSCLUB_PUSH_KEY   必填
    BEFORE_SHA           --auto 模式的基线提交（由 workflow 注入）

退出码：0 = 全部入库或跳过；1 = 有失败或被拒绝；2 = 环境或用法错误。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

__version__ = "2.0.0"

DEFAULT_API = "https://www.blogsclub.org/openPush"
CST = timezone(timedelta(hours=8))

MAX_TITLE = 200          # BlogsClub 限制
MAX_DESC = 200           # BlogsClub 限制
BATCH_LIMIT = 10         # 单次请求最多 10 篇（接口上限）
DEFAULT_BACKFILL = 10    # backfill 模式默认补推篇数，避免一口气打满日额度

HTTP_TIMEOUT = 20
RETRY_ATTEMPTS = 3
ZERO_SHA = re.compile(r"^0{7,40}$")

# date 的序列化方式。官方文档只给了 "2026-12-10 19:38:00" 一种示例，
# 其他格式是否被接受尚未验证，故做成可切换，默认沿用文档写法。
DATE_FORMATS = {
    "human": "%Y-%m-%d %H:%M:%S",
    "iso": "%Y-%m-%dT%H:%M:%S+08:00",
    "unix": None,
}


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #

def log(msg: str = "") -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print(f"[警告] {msg}", flush=True)


def die(msg: str, code: int = 2) -> None:
    print(f"[错误] {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def _utf8_stdio() -> None:
    """保证中文在 Windows 控制台与 CI 日志里都不变成乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def gh_error(msg: str) -> None:
    """GitHub Actions 注解，在 Actions 页面高亮显示。"""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::error::{msg}", flush=True)


def gh_notice(msg: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::notice::{msg}", flush=True)


# --------------------------------------------------------------------------- #
# 时间
# --------------------------------------------------------------------------- #

def parse_dt(value: str | None) -> datetime | None:
    """解析 `hugo list` 给出的 RFC3339 时间；0001-01-01 这类占位值视为未设置。"""
    if not value:
        return None
    s = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.year <= 1:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def format_date(dt: datetime, mode: str) -> str:
    if mode == "unix":
        return str(int(dt.timestamp()))
    return dt.astimezone(CST).strftime(DATE_FORMATS[mode])


def truncate(text: str | None, limit: int) -> tuple[str, bool]:
    """压平空白后按字符数截断（中文算一个字，与 BlogsClub 的“200 字”一致）。"""
    if not text:
        return "", False
    text = re.sub(r"\s+", " ", text).strip()
    return (text, False) if len(text) <= limit else (text[:limit], True)


# --------------------------------------------------------------------------- #
# Hugo
# --------------------------------------------------------------------------- #

def run(cmd: list[str], cwd: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def hugo_base_url(root: str, override: str | None) -> str:
    """问 Hugo 要 baseURL，而不是自己解析 hugo.yaml —— 多语言、环境变量覆盖都能对上。"""
    if override:
        return override.rstrip("/")
    try:
        proc = run(["hugo", "config"], root)
        if proc.returncode == 0:
            m = re.search(r"^baseurl\s*=\s*['\"]([^'\"]+)['\"]", proc.stdout, re.M | re.I)
            if m:
                return m.group(1).rstrip("/")
        else:
            detail = (proc.stderr or proc.stdout).strip()[:600]
            die("`hugo config` 执行失败，无法读取站点地址。请先确认 "
                f"`hugo` 能在本地正常构建：\n{detail}")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    die("无法从 `hugo config` 读取 baseURL。请确认已安装 Hugo，或在 hugo 配置中设置 baseURL")
    return ""


def hugo_list_all(root: str) -> list[dict]:
    """运行 `hugo list all`。该命令只读内容、不写磁盘，不会污染 public/ 或影响部署。"""
    try:
        proc = run(["hugo", "list", "all"], root)
    except FileNotFoundError:
        die("找不到 hugo 命令。请在 PATH 中安装 Hugo，或确认 workflow 里的安装步骤生效")
    except subprocess.TimeoutExpired:
        die("`hugo list all` 执行超时")
    if proc.returncode != 0:
        die(f"`hugo list all` 失败：\n{proc.stderr.strip()[:1200]}")

    rows = []
    for row in csv.DictReader(io.StringIO(proc.stdout)):
        if not row.get("path"):
            continue
        row["path"] = row["path"].replace("\\", "/")
        rows.append(row)
    return rows


def index_articles(rows: list[dict], sections: set[str]) -> dict[str, dict]:
    """保留指定 section 下的正文页，排除 _index.md 这类栏目页。"""
    return {
        r["path"]: r
        for r in rows
        if r.get("kind") == "page" and r.get("section") in sections
        and not r["path"].endswith("/_index.md")
        and "/." not in "/" + r["path"]
    }


def article_sections(rows: list[dict], configured: str = "") -> set[str]:
    """优先用显式配置；否则从内容页推断，常见 Hugo 目录零配置。"""
    if configured:
        return {configured}
    sections = {r.get("section", "") for r in rows if r.get("kind") == "page"}
    sections.discard("")
    if len(sections) == 1:
        only = next(iter(sections))
        if only in {"page", "pages"}:
            die(f"识别到的栏目是“{only}”，看起来是独立页面而不是文章。"
                "请在插件 jobs.push.env 下设置 SECTION 指向真正的文章目录")
        return sections
    candidates = sections & {"post", "posts", "blog", "articles"}
    if len(candidates) == 1:
        return candidates
    if not candidates:
        die("没有识别到唯一的文章目录。请在插件 jobs.push.env 下设置 "
            "SECTION，例如 SECTION: post")
    die("存在多个可能的文章目录：" + "、".join(sorted(candidates)) +
        "。为避免推错内容，请在插件 jobs.push.env 下明确设置 SECTION")


def same_site(link: str, base_url: str) -> bool:
    """只比主机名，容忍 http/https、端口、www、尾斜杠差异。"""
    try:
        a, b = urlparse(link), urlparse(base_url)
    except ValueError:
        return False
    host_a = (a.hostname or "").lower().removeprefix("www.")
    host_b = (b.hostname or "").lower().removeprefix("www.")
    return bool(host_a) and host_a == host_b


# --------------------------------------------------------------------------- #
# Front matter（只用来补 hugo list 不提供的 description）
# --------------------------------------------------------------------------- #

FM_RE = re.compile(r"\A\ufeff?---[ \t]*\n(.*?)\n---[ \t]*(\n|$)", re.S)


def read_front_matter(path: str) -> str:
    try:
        with open(path, encoding="utf-8-sig") as fh:
            raw = fh.read()
    except OSError as exc:
        warn(f"读取失败 {path}：{exc}")
        return ""
    m = FM_RE.match(raw.replace("\r\n", "\n"))
    return m.group(1) if m else ""


def fm_scalar(fm: str, key: str) -> str:
    """取单行标量或块标量（| / >）。够用即可，不追求完整 YAML 语义。"""
    if not fm:
        return ""
    lines = fm.split("\n")
    pattern = re.compile(r"^" + re.escape(key) + r"[ \t]*:[ \t]*(.*)$")
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if not m:
            continue
        raw = m.group(1).strip()

        if raw in ("|", ">", "|-", ">-", "|+", ">+"):
            block, style = [], raw[0]
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    block.append("")
                elif re.match(r"^[ \t]+\S", nxt):
                    block.append(nxt.strip())
                else:
                    break
            return ("\n" if style == "|" else " ").join(block).strip()

        if raw[:1] in ('"', "'"):
            q, body, out, j = raw[0], raw[1:], [], 0
            while j < len(body):
                if body[j] == q:
                    if q == "'" and j + 1 < len(body) and body[j + 1] == "'":
                        out.append("'")
                        j += 2
                        continue
                    break
                if body[j] == "\\" and q == '"' and j + 1 < len(body):
                    out.append(body[j + 1])
                    j += 2
                    continue
                out.append(body[j])
                j += 1
            return "".join(out)
        return raw
    return ""


# --------------------------------------------------------------------------- #
# 筛选与载荷
# --------------------------------------------------------------------------- #

def build_article(root: str, rel_path: str, row: dict, base_url: str) -> tuple[dict | None, str]:
    """返回 (载荷, 跳过原因)。载荷为 None 表示不推送。"""
    title = (row.get("title") or "").strip()
    link = (row.get("permalink") or "").strip()
    date_raw = row.get("date") or ""
    pub_raw = row.get("publishDate") or ""

    if str(row.get("draft", "")).lower() == "true":
        return None, "草稿（draft: true）"
    if not title:
        return None, "缺少标题"
    if not link:
        return None, "缺少公开链接（Hugo 未生成 permalink）"
    if not same_site(link, base_url):
        return None, f"链接域名与站点不一致：{link}"

    # 与 Hugo 一致：以 publishDate 判定上线时间，缺省回落 date
    effective = parse_dt(pub_raw) or parse_dt(date_raw)
    if effective is None:
        return None, "无法解析发布时间"
    if effective > datetime.now(timezone.utc):
        return None, f"未到发布时间（{effective.isoformat()}），到点后请用 backfill 补推"

    date_val = parse_dt(date_raw) or effective
    # 只读取工作树里仍存在的文章；被删除或改名前的旧路径跳过。
    if not os.path.isfile(os.path.join(root, rel_path)):
        return None, "文件不存在（可能已删除或改名）"
    fm = read_front_matter(os.path.join(root, rel_path))
    desc, desc_cut = truncate(fm_scalar(fm, "description"), MAX_DESC)
    title, title_cut = truncate(title, MAX_TITLE)

    article = {
        "title": title,
        "link": link,
        "date": date_val,
        "_path": rel_path,
        "_date_raw": date_raw,
        "_title_cut": title_cut,
        "_desc_cut": desc_cut,
    }
    if desc:
        article["description"] = desc
    return article, ""


def build_body(article: dict, date_mode: str) -> bytes:
    """单篇请求体：官方示例的 URL 编码表单，空格编码成 %20（对齐 PHP rawurlencode）。"""
    pairs = [("title", article["title"]), ("link", article["link"])]
    if article.get("description"):
        pairs.append(("description", article["description"]))
    pairs.append(("date", format_date(article["date"], date_mode)))
    return urlencode(pairs, quote_via=quote, safe="").encode("utf-8")


# --------------------------------------------------------------------------- #
# BC-PUSH-V2 签名
# --------------------------------------------------------------------------- #

def sign_body(body: bytes, push_id: str, push_key: str,
              timestamp: int | None = None,
              nonce: str | None = None) -> tuple[dict, dict]:
    """对最终发送的字节计算签名。返回 (请求头, 调试信息)。"""
    ts = str(int(time.time())) if timestamp is None else str(timestamp)
    nc = nonce or secrets.token_hex(16)   # 32 位十六进制，落在 8~64 位字母数字范围内
    body_hash = hashlib.sha256(body).hexdigest()

    canonical = "\n".join(["BC-PUSH-V2", push_id, ts, nc, "POST", body_hash])
    signature = hmac.new(push_key.encode("utf-8"),
                         canonical.encode("utf-8"),
                         hashlib.sha256).hexdigest()

    headers = {
        "Authorization": f"Bearer {push_id}.{ts}.{nc}.{signature}",
        "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        "User-Agent": f"bc-push-hugo/{__version__}",
        "Accept": "application/json",
    }
    debug = {"timestamp": ts, "nonce": nc, "body_hash": body_hash,
             "canonical": canonical, "signature": signature}
    return headers, debug


# --------------------------------------------------------------------------- #
# 发送与判定
# --------------------------------------------------------------------------- #

def post_once(api: str, body: bytes, push_id: str, push_key: str) -> tuple[int, str]:
    headers, _ = sign_body(body, push_id, push_key)  # 每次请求全新 timestamp / nonce / 签名
    req = Request(api, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (URLError, TimeoutError, OSError) as exc:
        return 0, str(exc)


def post_with_retry(api: str, body: bytes, push_id: str, push_key: str,
                    label: str, retries: int) -> tuple[int, str]:
    last = (0, "")
    for attempt in range(1, retries + 1):
        status, text = post_once(api, body, push_id, push_key)
        if 200 <= status < 300:
            return status, text
        last = (status, text)
        # 只对网络错误 / 429 / 5xx 重试；4xx 是请求本身有问题，重试只会浪费额度
        if not (status == 0 or status == 429 or status >= 500) or attempt == retries:
            break
        wait = 2 ** attempt
        log(f"  第 {attempt} 次失败（HTTP {status or '网络错误'}），{wait}s 后重试")
        time.sleep(wait)
    return last


def interpret(status: int, text: str) -> tuple[str, dict | None, str]:
    """返回 (结论, 响应对象, 说明)。结论：inserted / skipped / rejected / failed。"""
    if status == 0:
        return "failed", None, f"网络错误：{text[:200]}"
    if not (200 <= status < 300):
        hint = "（请检查 PushID / PushKey 与签名算法）" if status in (401, 403) else ""
        # 个别服务端可能把响应结构直接放在非 2xx 里，先尝试解析业务明细。
        try:
            payload = json.loads(text)
            detail = (payload.get("details") or [{}])[0]
            verdict = str(detail.get("status", "")).lower()
            if verdict in ("inserted", "skipped", "rejected"):
                return verdict, payload, detail.get("reason", "") or payload.get("msg", "")
        except (json.JSONDecodeError, AttributeError, IndexError, TypeError):
            pass
        return "failed", None, f"HTTP {status}{hint}：{text[:300]}"

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return "failed", None, f"响应不是合法 JSON：{text[:300]}"
    if not isinstance(payload, dict):
        return "failed", None, "响应结构异常"

    details = payload.get("details") or []
    detail = details[0] if details and isinstance(details[0], dict) else {}
    d_status = str(detail.get("status", "")).lower()
    reason = detail.get("reason", "")

    if payload.get("code") != 1:
        return "failed", payload, f"接口返回 code={payload.get('code')}：{payload.get('msg', '')}"

    if d_status in ("inserted", "skipped", "rejected"):
        names = {"inserted": "已入库，等待审核",
                 "skipped": "重复，已跳过",
                 "rejected": "被拒绝"}
        return d_status, payload, reason or names[d_status]

    # code=1 却没有逐条明细时按计数判断 —— 绝不仅凭 HTTP 200 认定成功
    if payload.get("inserted"):
        return "inserted", payload, payload.get("msg", "已入库")
    if payload.get("skipped"):
        return "skipped", payload, payload.get("msg", "重复，已跳过")
    return "failed", payload, payload.get("msg", "无法判定推送结果")


# --------------------------------------------------------------------------- #
# 目标收集
# --------------------------------------------------------------------------- #

def git_changed(root: str, before: str, after: str, sections: set[str]) -> tuple[list[str], str]:
    """返回 (本次 push 新增的文章, 基线说明)。

    首次 push、新建分支、强制推送、rebase 这四种情况下 before 不可用，
    diff 会退化成「所有文件都是新增」。必须拦住，否则一次把全部历史文章推上去。
    """
    if not before or ZERO_SHA.match(before):
        return [], "首次推送或新建分支（before 提交不存在）→ 按基线处理，不推历史文章"

    try:
        if run(["git", "cat-file", "-e", f"{before}^{{commit}}"], root).returncode != 0:
            return [], (f"找不到 before 提交 {before[:8]}（可能因为浅克隆或强制推送）"
                        "→ 按基线处理，不推历史文章")
        if run(["git", "merge-base", "--is-ancestor", before, after], root).returncode != 0:
            return [], (f"before 提交不是 after 的祖先（可能因为强制推送或 rebase）"
                        "→ 按基线处理，不推历史文章")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return [], "无法调用 git → 跳过本次推送"

    # -z：路径按 NUL 分隔、原样输出 UTF-8。否则 git 会把中文路径转义成
    # "content/post/\350\241\214\345\226\204.md" 并加引号，导致后面的
    # content/post/ 前缀与 .md 后缀判断全部失配，文章被静默丢弃。
    proc = run(["git", "-c", "core.quotepath=false", "diff", "--name-only", "-z",
                "--diff-filter=A", before, after, "--", "content/"], root)
    if proc.returncode != 0:
        return [], f"`git diff` 失败：{proc.stderr.strip()[:300]}"

    files = [p.strip().replace("\\", "/") for p in proc.stdout.split("\0") if p.strip()]
    matched = [f for f in files
               if f.startswith(tuple(f"content/{s}/" for s in sections))
               and f.endswith(".md") and not f.endswith("/_index.md")]
    if files and not matched:
        # 有改动却一篇都没识别出来，通常是目录配置不对；必须让用户看见，不能静默成功
        return [], ("本次新增的内容文件不在识别的文章目录内，已忽略："
                    + "、".join(files[:5])
                    + ("…" if len(files) > 5 else "")
                    + "。如果这些确实是文章，请检查 SECTION 设置")
    return matched, ""


def collect_targets(args, root: str, articles: dict[str, dict]) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    targets: list[str] = []

    if args.auto:
        changed, note = git_changed(root, args.before, args.after, args.sections)
        if note:
            notes.append(note)
        targets.extend(changed)

    if args.changed:
        for line in sys.stdin.read().splitlines():
            p = line.strip().replace("\\", "/")
            if not p or p.startswith("#"):
                continue
            if p not in articles:
                notes.append(f"{p}：不是已识别目录中的正式内容页，跳过")
                continue
            targets.append(p)

    for p in args.single or []:
        p = p.strip().replace("\\", "/")
        if os.path.isabs(p):
            p = os.path.relpath(p, root).replace("\\", "/")
        if p not in articles:
            die(f"这篇文章不在 Hugo 可识别的文章列表中：{p}。"
                "请检查路径、section 设置、draft 和 build 配置")
        targets.append(p)

    if args.all:
        eligible, skipped = [], {}
        for rel, row in articles.items():
            art, why = build_article(root, rel, row, args.base_url_resolved)
            if art is not None:
                eligible.append((art["date"], rel))
            else:
                key = why.split("（")[0]
                skipped[key] = skipped.get(key, 0) + 1
        eligible.sort()
        targets.extend(rel for _, rel in eligible)
        if skipped:
            detail = "、".join(f"{k} {v} 篇" for k, v in sorted(skipped.items()))
            notes.append(f"共 {len(articles)} 篇文章，其中 {detail} 已跳过，"
                         f"实际可推 {len(eligible)} 篇")

    seen, uniq = set(), []
    for p in targets:
        if p not in seen:
            seen.add(p)
            uniq.append(p)

    # 只有 backfill（补历史）默认限量；增量推送不截断，否则超出部分会永久漏推
    limit = args.limit if args.limit is not None else (DEFAULT_BACKFILL if args.all else 0)
    if limit and len(uniq) > limit:
        notes.append(f"共 {len(uniq)} 篇待推送，本次处理最早的 {limit} 篇，"
                     f"剩余 {len(uniq) - limit} 篇请再次运行")
        uniq = uniq[:limit]

    return uniq, notes


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="push.py",
        description="BlogsClub 主动推送（BC-PUSH-V2）· Hugo 专用",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="凭证从环境变量 BLOGSCLUB_PUSH_ID / BLOGSCLUB_PUSH_KEY 读取。",
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--auto", action="store_true",
                     help="只推 before..after 之间新增的文章（CI 默认）")
    src.add_argument("--changed", action="store_true",
                     help="从标准输入读文件列表，每行一个路径")
    src.add_argument("--single", action="append", metavar="PATH",
                     help="推送指定文章（可重复）")
    src.add_argument("--all", action="store_true",
                     help="按发布时间升序补推历史文章")

    ap.add_argument("--before", default="", help="基线提交（默认读环境变量 BEFORE_SHA）")
    ap.add_argument("--after", default="HEAD", help="目标提交，默认 HEAD")
    ap.add_argument("--dry-run", action="store_true", help="只打印请求内容，不发请求")
    ap.add_argument("--section", default="", help="文章 Hugo section，默认自动识别")
    ap.add_argument("--date-mode", choices=sorted(DATE_FORMATS), default="human",
                    help="date 字段格式，默认 human")
    ap.add_argument("--limit", type=int, default=None, help="本次最多推几篇")
    ap.add_argument("--api-url", default=os.environ.get("BLOGSCLUB_API_URL", DEFAULT_API),
                    help="接口地址，默认官方地址")
    ap.add_argument("--base-url", default=None, help="站点 baseURL，默认从 hugo config 读取")
    ap.add_argument("--retries", type=int, default=RETRY_ATTEMPTS, help="网络失败重试次数")
    ap.add_argument("--root", default=None, help="仓库根目录，默认当前目录")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return ap


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    args = build_parser().parse_args(argv)
    if args.limit is not None and args.limit < 1:
        die("--limit 必须是大于 0 的整数")
    if args.retries < 1 or args.retries > 10:
        die("--retries 必须在 1～10 之间")
    if args.section and not re.fullmatch(r"[A-Za-z0-9_-]+", args.section):
        die("--section 只允许字母、数字、下划线与连字符")
    if os.environ.get("BLOGSCLUB_API_URL"):
        parsed = urlparse(args.api_url)
        if parsed.scheme not in ("http", "https"):
            die("接口地址只支持 http / https")
    root = os.path.abspath(args.root or os.getcwd())
    if not os.path.isdir(root):
        die(f"目录不存在：{root}")

    if args.auto and not args.before:
        args.before = os.environ.get("BEFORE_SHA", "")

    push_id = os.environ.get("BLOGSCLUB_PUSH_ID", "").strip()
    push_key = os.environ.get("BLOGSCLUB_PUSH_KEY", "").strip()

    if not args.dry_run:
        if not push_id or not push_key:
            die("缺少环境变量 BLOGSCLUB_PUSH_ID / BLOGSCLUB_PUSH_KEY。"
                "请在仓库 Settings → Secrets and variables → Actions 中添加")
        if push_id.upper().startswith("YOUR") or push_key.upper().startswith("YOUR"):
            die("检测到示例占位凭证，请填入真实值")

    args.base_url_resolved = hugo_base_url(root, args.base_url)
    log(f"站点：{args.base_url_resolved}")
    log(f"模式：{'试运行（不发请求）' if args.dry_run else '真实推送'}"
        f"｜date 格式：{args.date_mode}")
    log("")

    rows = hugo_list_all(root)
    args.sections = article_sections(rows, args.section)
    log(f"识别到文章栏目：{', '.join(sorted(args.sections))}")
    articles = index_articles(rows, args.sections)
    targets, notes = collect_targets(args, root, articles)
    for note in notes:
        log(f"提示 · {note}")

    if not targets:
        log("没有需要推送的文章。")
        return 0

    results: list[tuple[str, str, str]] = []
    for rel in targets:
        row = articles.get(rel)
        if row is None:
            log(f"跳过 · {rel}：不在 Hugo 的文章列表中（可能被 build 规则排除）")
            continue

        article, skip_reason = build_article(root, rel, row, args.base_url_resolved)
        if article is None:
            log(f"跳过 · {rel}：{skip_reason}")
            continue

        body = build_body(article, args.date_mode)

        log(f"文章 · {rel}")
        log(f"  标题：{article['title']}{'（已截断）' if article['_title_cut'] else ''}")
        log(f"  链接：{article['link']}")
        log(f"  日期：{format_date(article['date'], args.date_mode)}"
            f"（原文 {article['_date_raw']}）")
        if article.get("description"):
            log(f"  摘要：{article['description']}{'（已截断）' if article['_desc_cut'] else ''}")
        else:
            log("  摘要：（空，不提交该字段）")

        if args.dry_run:
            _, dbg = sign_body(body, push_id or "DRY_RUN_PUSH_ID", "DRY_RUN_PLACEHOLDER_KEY")
            log(f"  请求体（{len(body)} 字节，逐字节参与 SHA256）：")
            log(f"    {body.decode('utf-8')}")
            log("  待签名字符串：")
            for line in dbg["canonical"].split("\n"):
                log(f"    {line}")
            log(f"  签名（占位密钥，不可用于真实请求）：{dbg['signature'][:16]}…"
                f"（{len(dbg['signature'])} 位）")
            log("")
            results.append((rel, "dry-run", ""))
            continue

        status, text = post_with_retry(args.api_url, body, push_id, push_key,
                                       rel, max(1, args.retries))
        verdict, payload, note = interpret(status, text)
        results.append((rel, verdict, note))

        icon = {"inserted": "✓ 入库", "skipped": "· 跳过",
                "rejected": "✗ 拒绝"}.get(verdict, "✗ 失败")
        log(f"  {icon}：{note}")
        if payload and payload.get("remaining") is not None:
            log(f"  今日剩余额度：{payload.get('remaining')} 篇")
        if verdict == "failed" and text:
            log(f"  原始响应：{text[:400]}")
        log("")

    log("—— 汇总 ——")
    counts: dict[str, int] = {}
    for rel, verdict, note in results:
        counts[verdict] = counts.get(verdict, 0) + 1
        log(f"  {verdict:<9} {rel}  {note}")
    log("  " + "，".join(f"{k}: {v}" for k, v in counts.items()))

    if args.dry_run:
        return 0

    failed = [r for r in results if r[1] in ("failed", "rejected")]
    if failed:
        gh_error(f"{len(failed)} 篇未成功推送。可用 backfill 模式或 mode=single 手动补推")
        return 1

    gh_notice(f"推送完成：共 {len(results)} 篇，全部入库或已存在")
    return 0


if __name__ == "__main__":
    sys.exit(main())
