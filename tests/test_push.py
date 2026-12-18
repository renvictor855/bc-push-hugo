#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bc-push-hugo 的自动化测试。

运行：python -m unittest discover -s tests -v
无第三方依赖，CI 与本地都能直接跑。
"""

import hashlib
import hmac
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# 插件以单文件发布，测试直接针对发布物，避免“测试通过但插件是旧的”
PLUGIN = os.path.join(ROOT, "blogsclub-push.yml")


def _extract_core() -> str:
    """从单文件插件的 heredoc 里取出可读源码用于测试。

    YAML 块标量会剥掉公共缩进，所以这里同样按第一行正文的缩进还原。
    """
    with open(PLUGIN, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    start = next(i for i, l in enumerate(lines)
                 if "BLOGSCLUB_PYTHON" in l and l.strip().startswith("cat >"))
    end = next(i for i, l in enumerate(lines)
               if l.strip() == "BLOGSCLUB_PYTHON" and i > start)
    body = lines[start + 1:end]
    indent = len(body[0]) - len(body[0].lstrip())
    return "\n".join(l[indent:] if l.strip() else "" for l in body) + "\n"


CORE = _extract_core()
push = types.ModuleType("push")
push.__dict__["__file__"] = PLUGIN
exec(compile(CORE, PLUGIN, "exec"), push.__dict__)


class TestSignature(unittest.TestCase):
    """BC-PUSH-V2 签名必须能被服务端用同一算法独立复现。"""

    BODY = b"title=abc&link=https%3A%2F%2Fexample.com%2Fp%2Fx%2F&date=2026-12-10%2019%3A38%3A00"

    def test_matches_independent_implementation(self):
        headers, dbg = push.sign_body(self.BODY, "PID", "KEY",
                                      timestamp=1700000000, nonce="a" * 32)
        body_hash = hashlib.sha256(self.BODY).hexdigest()
        canonical = "BC-PUSH-V2\nPID\n1700000000\n" + "a" * 32 + "\nPOST\n" + body_hash
        expected = hmac.new(b"KEY", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(dbg["canonical"], canonical)
        self.assertEqual(dbg["signature"], expected)
        self.assertEqual(headers["Authorization"],
                         f"Bearer PID.1700000000.{'a' * 32}.{expected}")

    def test_signature_format(self):
        _, dbg = push.sign_body(self.BODY, "PID", "KEY")
        sig = dbg["signature"]
        self.assertEqual(len(sig), 64)
        self.assertEqual(sig, sig.lower())
        self.assertTrue(all(c in "0123456789abcdef" for c in sig))

    def test_nonce_unique_per_call(self):
        a = push.sign_body(self.BODY, "P", "K")[1]
        b = push.sign_body(self.BODY, "P", "K")[1]
        self.assertNotEqual(a["nonce"], b["nonce"])
        self.assertNotEqual(a["signature"], b["signature"])
        # 8~64 位字母数字
        self.assertGreaterEqual(len(a["nonce"]), 8)
        self.assertLessEqual(len(a["nonce"]), 64)
        self.assertTrue(a["nonce"].isalnum())

    def test_authorization_has_four_parts(self):
        headers, _ = push.sign_body(self.BODY, "PID", "KEY")
        token = headers["Authorization"].split(" ", 1)[1]
        parts = token.split(".")
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[0], "PID")

    def test_body_hash_is_over_exact_bytes(self):
        _, a = push.sign_body(b"x=1", "P", "K", timestamp=1, nonce="n" * 8)
        _, b = push.sign_body(b"x=1 ", "P", "K", timestamp=1, nonce="n" * 8)
        self.assertNotEqual(a["body_hash"], b["body_hash"])


class TestResponseInterpretation(unittest.TestCase):
    """不能只看 HTTP 200 就认定成功。"""

    def _p(self, **kw):
        return json.dumps(kw, ensure_ascii=False)

    def test_inserted(self):
        v, _, note = push.interpret(200, self._p(code=1, inserted=1, skipped=0, rejected=0,
                                                 details=[{"status": "inserted",
                                                           "reason": "已入库，等待审核"}]))
        self.assertEqual(v, "inserted")
        self.assertEqual(note, "已入库，等待审核")

    def test_skipped(self):
        v, _, _ = push.interpret(200, self._p(code=1, inserted=0, skipped=1, rejected=0,
                                              details=[{"status": "skipped"}]))
        self.assertEqual(v, "skipped")

    def test_rejected(self):
        v, _, _ = push.interpret(200, self._p(code=1, inserted=0, skipped=0, rejected=1,
                                              details=[{"status": "rejected",
                                                        "reason": "域名不符"}]))
        self.assertEqual(v, "rejected")

    def test_business_code_failure(self):
        v, _, note = push.interpret(200, self._p(code=0, msg="签名错误"))
        self.assertEqual(v, "failed")
        self.assertIn("签名错误", note)

    def test_http_200_but_empty_shell_is_failure(self):
        v, _, _ = push.interpret(200, self._p(code=1, msg="ok"))
        self.assertEqual(v, "failed")

    def test_http_401(self):
        v, _, note = push.interpret(401, "Unauthorized")
        self.assertEqual(v, "failed")
        self.assertIn("401", note)

    def test_non_json(self):
        v, _, _ = push.interpret(200, "<html>oops</html>")
        self.assertEqual(v, "failed")

    def test_network_error(self):
        v, _, _ = push.interpret(0, "connection reset")
        self.assertEqual(v, "failed")


class TestRetry(unittest.TestCase):

    def setUp(self):
        self.calls = 0
        self._orig = push.post_once

    def tearDown(self):
        push.post_once = self._orig

    def _script(self, outcomes):
        it = iter(outcomes)

        def fake(api, body, pid, key):
            self.calls += 1
            return next(it)
        push.post_once = fake

    def test_retries_on_5xx(self):
        self._script([(500, "boom"), (500, "boom"),
                      (200, '{"code":1,"inserted":1}')])
        status, _ = push.post_with_retry("u", b"b", "P", "K", "t", 3)
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, 3)

    def test_no_retry_on_401(self):
        self._script([(401, "no")])
        status, _ = push.post_with_retry("u", b"b", "P", "K", "t", 3)
        self.assertEqual(status, 401)
        self.assertEqual(self.calls, 1)

    def test_retries_on_network_error(self):
        self._script([(0, "reset"), (200, '{"code":1,"inserted":1}')])
        status, _ = push.post_with_retry("u", b"b", "P", "K", "t", 2)
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, 2)


class TestFrontMatter(unittest.TestCase):

    def test_quoted_and_plain(self):
        fm = 'title: 标题\ndescription: "带 引号 的摘要"\n'
        self.assertEqual(push.fm_scalar(fm, "description"), "带 引号 的摘要")
        fm2 = "title: t\ndescription: 无引号摘要\n"
        self.assertEqual(push.fm_scalar(fm2, "description"), "无引号摘要")

    def test_block_scalar(self):
        fm = "description: >\n  第一行\n  第二行\n"
        self.assertEqual(push.fm_scalar(fm, "description"), "第一行 第二行")

    def test_colon_inside_value(self):
        fm = 'description: "时间: 2026-12-10 19:38"\n'
        self.assertEqual(push.fm_scalar(fm, "description"), "时间: 2026-12-10 19:38")

    def test_missing_key(self):
        self.assertEqual(push.fm_scalar("title: t\n", "description"), "")

    def test_single_quoted_with_escape(self):
        fm = "description: 'it''s fine'\n"
        self.assertEqual(push.fm_scalar(fm, "description"), "it's fine")


class TestTruncate(unittest.TestCase):

    def test_cjk_counts_as_one(self):
        out, cut = push.truncate("长" * 250, 200)
        self.assertEqual(len(out), 200)
        self.assertTrue(cut)

    def test_no_cut(self):
        out, cut = push.truncate("短摘要", 200)
        self.assertEqual(out, "短摘要")
        self.assertFalse(cut)

    def test_collapses_whitespace(self):
        self.assertEqual(push.truncate("a\n\n  b\tc", 200)[0], "a b c")

    def test_none(self):
        self.assertEqual(push.truncate(None, 200), ("", False))


class TestDateHandling(unittest.TestCase):

    def test_rfc3339(self):
        dt = push.parse_dt("2026-12-10T19:38:00+08:00")
        self.assertEqual(dt.year, 2026)
        self.assertEqual(push.format_date(dt, "human"), "2026-12-10 19:38:00")

    def test_zero_placeholder_is_unset(self):
        self.assertIsNone(push.parse_dt("0001-01-01T00:00:00Z"))

    def test_iso_and_unix_modes(self):
        dt = push.parse_dt("2026-12-10T19:38:00+08:00")
        self.assertEqual(push.format_date(dt, "iso"), "2026-12-10T19:38:00+08:00")
        self.assertEqual(push.format_date(dt, "unix"), str(int(dt.timestamp())))

    def test_pure_date_is_utc_midnight(self):
        # Hugo 把纯日期当 UTC 零点，故北京时间是 08:00
        dt = push.parse_dt("2026-06-21T00:00:00Z")
        self.assertEqual(push.format_date(dt, "human"), "2026-06-21 08:00:00")


class TestSameSite(unittest.TestCase):

    def test_matches(self):
        self.assertTrue(push.same_site("https://a.com/p/x/", "https://a.com"))
        self.assertTrue(push.same_site("http://a.com/p/x/", "https://a.com"))
        self.assertTrue(push.same_site("https://www.a.com/p/", "https://a.com"))

    def test_mismatch(self):
        self.assertFalse(push.same_site("https://evil.com/p/x/", "https://a.com"))


class TestBuildBody(unittest.TestCase):

    def test_spaces_encoded_as_percent20(self):
        art = {"title": "a b", "link": "https://a.com/p/x/",
               "date": push.parse_dt("2026-12-10T19:38:00+08:00")}
        body = push.build_body(art, "human").decode()
        self.assertIn("title=a%20b", body)
        self.assertNotIn("+", body)

    def test_special_chars(self):
        art = {"title": "100% & 好", "link": "https://a.com/p/x/",
               "date": push.parse_dt("2026-12-10T19:38:00+08:00")}
        body = push.build_body(art, "human").decode()
        self.assertIn("%25", body)   # %
        self.assertIn("%26", body)   # &

    def test_omits_empty_description(self):
        art = {"title": "t", "link": "https://a.com/p/x/",
               "date": push.parse_dt("2026-12-10T19:38:00+08:00")}
        self.assertNotIn("description", push.build_body(art, "human").decode())


# --------------------------------------------------------------------------- #
# 真实 git 仓库测试：基线保护是最容易出错、也最难靠肉眼发现的部分
# --------------------------------------------------------------------------- #

HUGO_YAML = ('baseURL: "https://example.com/"\ntitle: t\n'
             "permalinks:\n  post: /p/:slug/\n")


def _post(title, slug, date, extra=""):
    return (f"---\ntitle: {title}\ndescription: d\nurl: /p/{slug}\n"
            f"date: {date}\n{extra}---\nx\n")


class GitRepoCase(unittest.TestCase):
    """建一个真实 git 仓库，验证增量识别与四种基线保护。"""

    def setUp(self):
        if not shutil.which("git") or not shutil.which("hugo"):
            self.skipTest("需要 git 与 hugo")
        self.dir = tempfile.mkdtemp()
        self.repo = os.path.join(self.dir, "repo")
        os.makedirs(os.path.join(self.repo, "content", "post"))

        def g(*a):
            subprocess.run(["git", *a], cwd=self.repo, check=True,
                           capture_output=True)
        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@example.com")
        g("config", "user.name", "t")
        with open(os.path.join(self.repo, "hugo.yaml"), "w", encoding="utf-8") as f:
            f.write(HUGO_YAML)
        for i in (1, 2, 3):
            self.write(f"old{i}.md", _post(f"历史{i}", f"old{i}", f"2026-01-0{i}"))
        g("add", "-A")
        g("commit", "-qm", "init")
        self.c1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo,
                                 capture_output=True, text=True).stdout.strip()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, content):
        with open(os.path.join(self.repo, "content", "post", name), "w",
                  encoding="utf-8") as f:
            f.write(content)

    def commit(self):
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=self.repo, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo,
                              capture_output=True, text=True).stdout.strip()

    def changed(self, before, after="HEAD"):
        files, note = push.git_changed(self.repo, before, after, {"post"})
        return files, note

    # --- 四种基线场景：都不应该推任何东西 ---
    def test_first_push_all_zero_before(self):
        files, note = self.changed("0" * 40)
        self.assertEqual(files, [])
        self.assertIn("基线", note)

    def test_force_push_unknown_before(self):
        files, note = self.changed("deadbeef" * 5)
        self.assertEqual(files, [])
        self.assertIn("基线", note)

    def test_before_not_ancestor(self):
        subprocess.run(["git", "checkout", "-q", "-b", "side", self.c1],
                       cwd=self.repo, check=True)
        self.write("side.md", _post("旁支", "side", "2026-05-01"))
        side = self.commit()
        subprocess.run(["git", "checkout", "-q", "main"], cwd=self.repo, check=True)
        files, note = self.changed(side)
        self.assertEqual(files, [])
        self.assertIn("基线", note)

    def test_empty_before(self):
        files, note = self.changed("")
        self.assertEqual(files, [])
        self.assertIn("基线", note)

    # --- 正常增量 ---
    def test_only_new_file_is_picked(self):
        self.write("new.md", _post("新文章", "new", "2026-12-01"))
        self.commit()
        files, note = self.changed(self.c1)
        self.assertEqual(note, "")
        self.assertEqual(files, ["content/post/new.md"])

    def test_modifying_old_post_is_not_pushed(self):
        with open(os.path.join(self.repo, "content", "post", "old1.md"), "a",
                  encoding="utf-8") as f:
            f.write("\n追加一段。\n")
        with open(os.path.join(self.repo, "content", "post", "old1.md"),
                  encoding="utf-8") as f:
            text = f.read().replace("date: 2026-01-01",
                                    "date: 2026-01-01\nlastmod: 2026-12-13")
        with open(os.path.join(self.repo, "content", "post", "old1.md"), "w",
                  encoding="utf-8") as f:
            f.write(text)
        self.commit()
        files, _ = self.changed(self.c1)
        self.assertEqual(files, [])

    def test_index_md_excluded(self):
        self.write("_index.md", "---\ntitle: 栏目\n---\n")
        self.commit()
        files, _ = self.changed(self.c1)
        self.assertEqual(files, [])

    def test_chinese_filename_is_recognized(self):
        """git 默认会把中文路径转义成 \\350\\241\\214 并加引号，
        必须用 -z / quotepath=false 拿到原样路径，否则中文文件名永远推不上去。"""
        self.write("行善.md", _post("行善", "benevolence", "2026-12-19"))
        self.commit()
        files, note = self.changed(self.c1)
        self.assertEqual(files, ["content/post/行善.md"])
        self.assertEqual(note, "")

    def test_mixed_ascii_and_chinese(self):
        self.write("plain.md", _post("英文名", "plain", "2026-12-19"))
        self.write("带 空格 的中文.md", _post("带空格", "spaced", "2026-12-19"))
        self.commit()
        files, _ = self.changed(self.c1)
        self.assertIn("content/post/plain.md", files)
        self.assertIn("content/post/带 空格 的中文.md", files)
        self.assertEqual(len(files), 2)

    def test_unrelated_section_is_reported_not_silent(self):
        """有新增内容但不在文章目录时，必须给出提示而不是静默成功。"""
        os.makedirs(os.path.join(self.repo, "content", "notes"), exist_ok=True)
        with open(os.path.join(self.repo, "content", "notes", "x.md"), "w",
                  encoding="utf-8") as f:
            f.write("---\ntitle: 笔记\n---\n")
        self.commit()
        files, note = self.changed(self.c1)
        self.assertEqual(files, [])
        self.assertIn("不在识别的文章目录内", note)

    def test_multiple_new_files_all_kept(self):
        for i in range(12):
            self.write(f"n{i}.md", _post(f"批量{i}", f"n{i}", "2026-12-01"))
        self.commit()
        files, _ = self.changed(self.c1)
        self.assertEqual(len(files), 12)


class TestArticleFiltering(GitRepoCase):
    """在真实 Hugo 项目上验证筛选与链接生成。"""

    def setUp(self):
        super().setUp()
        self.base = push.hugo_base_url(self.repo, None)
        self.rows = push.index_articles(push.hugo_list_all(self.repo), {"post"})

    def art(self, rel):
        return push.build_article(self.repo, rel, self.rows[rel], self.base)

    def test_normal(self):
        a, why = self.art("content/post/old1.md")
        self.assertIsNotNone(a, why)
        self.assertEqual(a["link"], "https://example.com/p/old1/")

    def test_draft_skipped(self):
        self.write("d.md", _post("草稿", "d", "2026-01-01", extra="draft: true\n"))
        self.rows = push.index_articles(push.hugo_list_all(self.repo), {"post"})
        self.rows["content/post/d.md"]["draft"] = "true"
        a, why = self.art("content/post/d.md")
        self.assertIsNone(a)
        self.assertIn("草稿", why)

    def test_future_skipped(self):
        self.write("f.md", _post("未来", "f", "2027-06-01"))
        self.rows = push.index_articles(push.hugo_list_all(self.repo), {"post"})
        a, why = self.art("content/post/f.md")
        self.assertIsNone(a)
        self.assertIn("未到发布时间", why)

    def test_publish_date_respected(self):
        self.write("p.md", _post("定时", "p", "2026-01-01",
                                 extra="publishDate: 2027-01-01T00:00:00+08:00\n"))
        self.rows = push.index_articles(push.hugo_list_all(self.repo), {"post"})
        a, why = self.art("content/post/p.md")
        self.assertIsNone(a)
        self.assertIn("未到发布时间", why)

    def test_link_uses_hugo_permalink_not_filename(self):
        """文件名与 url 不一致时，必须用 Hugo 算出的 permalink。"""
        self.write("weird-filename.md", _post("奇怪文件名", "real-slug", "2026-01-01"))
        self.rows = push.index_articles(push.hugo_list_all(self.repo), {"post"})
        a, why = self.art("content/post/weird-filename.md")
        self.assertIsNotNone(a, why)
        self.assertEqual(a["link"], "https://example.com/p/real-slug/")


class TestInterpreterEdge(unittest.TestCase):

    def test_details_list_multi(self):
        payload = json.dumps({"code": 1, "inserted": 1, "skipped": 0, "rejected": 0,
                              "details": [{"status": "inserted", "reason": "ok"}]})
        v, _, _ = push.interpret(200, payload)
        self.assertEqual(v, "inserted")

    def test_list_payload_is_failure(self):
        v, _, _ = push.interpret(200, "[]")
        self.assertEqual(v, "failed")


class TestPluginFile(unittest.TestCase):
    """插件必须是可直接落盘使用的单个 workflow 文件。"""

    def setUp(self):
        with open(PLUGIN, encoding="utf-8") as fh:
            self.text = fh.read()
        self.doc = yaml.safe_load(self.text)

    def test_is_valid_workflow(self):
        self.assertEqual(self.doc["name"], "BlogsClub 推送")
        self.assertIn("push", self.doc["jobs"])

    def test_embedded_python_is_complete(self):
        self.assertIn("BC-PUSH-V2", CORE)
        self.assertIn("def sign_body", CORE)
        compile(CORE, PLUGIN, "exec")      # 语法错误会在这里抛出

    def test_triggers_need_no_extra_config(self):
        triggers = self.doc.get("on", self.doc.get(True))
        # 不限分支，只限内容目录：适配 main / master 与任意文章目录
        self.assertEqual(triggers["push"]["paths"], ["content/**"])
        self.assertNotIn("branches", triggers["push"])
        self.assertIn("workflow_dispatch", triggers)

    def test_least_privilege_and_no_state_write(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        self.assertIn("persist-credentials: false", self.text)
        # 只检查真正会被执行的命令；提示文案里出现 “git push” 字样不算写操作
        steps = self.doc["jobs"]["push"]["steps"]
        executed = "\n".join(s["run"] for s in steps if "run" in s)
        self.assertNotRegex(
            executed,
            r"(?m)^\s*(git\s+(push|commit|add|tag|checkout\s+-b)|gh\s+)\b")
        # 凭证绝不能出现在落盘的脚本里，只能经环境变量传入
        self.assertNotRegex(executed, r"(?i)(push[_-]?key|push[_-]?id)\s*=\s*['\"][^'\"$]")

    def test_secrets_are_only_referenced(self):
        self.assertIn("secrets.BLOGSCLUB_PUSH_ID", self.text)
        self.assertIn("secrets.BLOGSCLUB_PUSH_KEY", self.text)
        # 真实凭证绝不能出现在发布物里
        self.assertNotRegex(self.text, r"[0-9a-f]{64}")

    def test_python_core_is_indented_for_yaml(self):
        step = self.doc["jobs"]["push"]["steps"][-1]["run"]
        self.assertIn("BLOGSCLUB_PYTHON", step)
        self.assertIn("--auto", step)


class TestSectionDetection(unittest.TestCase):
    """目录推断错了会推出站内所有页面，必须逐类验证。"""

    def rows(self, *sections):
        return [{"path": f"content/{s}/a.md", "kind": "page", "section": s}
                for s in sections]

    def test_single_section_is_used(self):
        self.assertEqual(push.article_sections(self.rows("blog")), {"blog"})

    def test_common_names_win_over_unknown(self):
        self.assertEqual(push.article_sections(self.rows("blog", "notes")), {"blog"})

    def test_multiple_common_names_abort(self):
        with self.assertRaises(SystemExit):
            push.article_sections(self.rows("post", "blog"))

    def test_explicit_section_overrides(self):
        self.assertEqual(push.article_sections(self.rows("blog", "notes"), "notes"),
                         {"notes"})

    def test_pages_only_is_rejected(self):
        with self.assertRaises(SystemExit):
            push.article_sections(self.rows("page"))

    def test_no_content_pages_abort(self):
        with self.assertRaises(SystemExit):
            push.article_sections([])

    def test_index_and_hidden_files_are_excluded(self):
        rows = self.rows("post") + [
            {"path": "content/post/_index.md", "kind": "page", "section": "post"},
            {"path": "content/post/.draft.md", "kind": "page", "section": "post"},
        ]
        self.assertEqual(list(push.index_articles(rows, {"post"})),
                         ["content/post/a.md"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
