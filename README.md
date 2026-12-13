# bc-push-hugo

**一个文件，让 Hugo 新文章自动进入 BlogsClub 待审核队列。**

照常写 Markdown、`git push`；插件读取 Hugo 的真实文章链接，完成签名并推送到 BlogsClub。历史文章默认不推，修改旧文章不会重复推。

- **一个插件文件**：下载 `blogsclub-push.yml`，放到自己的博客仓库即可。
- **零业务依赖**：不需要 `pip install`、Node.js、数据库或另一个脚本。
- **不改博客**：不动主题、文章、Hugo 配置，也不影响 Vercel 部署。
- **自动补全信息**：站点地址、文章目录、真实链接均交给 Hugo 判断。
- **失败能补救**：网络错误自动重试，也支持手动补推单篇或历史文章。

> 适用：GitHub 托管的 Hugo 博客，文章位于 `content/` 下，使用 GitHub Actions。  
> 不适用：Astro / Hexo 等其他框架，或纯本地、没有 GitHub 仓库的博客。

## 5 分钟安装

### 1. 准备 BlogsClub 凭证

在 [BlogsClub](https://www.blogsclub.org/) 创建主动推送凭证，保存 **PushID** 和 **PushKey**。

**IP 白名单留空**：GitHub Actions 的出口 IP 不固定。

### 2. 把凭证存进博客仓库

打开**你的博客仓库**：

`Settings → Secrets and variables → Actions → New repository secret`

依次添加两条，注意名称和值不要填反：

| Name（名称） | Secret（值） |
|---|---|
| `BLOGSCLUB_PUSH_ID` | 你的 PushID |
| `BLOGSCLUB_PUSH_KEY` | 你的 PushKey |

最终列表中应有这两个名称。**不要把 PushKey 写进插件、文章或提交记录。**

### 3. 下载并安装插件

**[下载插件 blogsclub-push.yml](https://github.com/renvictor855/bc-push-hugo/raw/main/blogsclub-push.yml)**（打开后右键另存为）。

把它放到**你的博客仓库**的以下位置：

```text
你的博客仓库/
├── content/
│   └── post/                       # 你的文章，不需要移动
├── .github/
│   └── workflows/
│       └── blogsclub-push.yml     # 插件放这里
└── hugo.yaml                       # hugo.toml / hugo.json 也支持
```

只需要这一个文件。无需下载本仓库的 README、测试或源码，也无需 clone 本仓库。

**全程不碰命令行的做法**：在博客仓库网页点 `Add file → Upload files`，先在仓库中建立 `.github/workflows/`，再上传插件；或选 `Create new file`，文件名填 `.github/workflows/blogsclub-push.yml`，粘贴插件全文。提交到默认分支。

只监听 `content/` 下的改动，**任何默认分支都适用**（`main` / `master` 都行，无需修改）。改主题、改样式、改 Hugo 配置都不会触发这个流程。

> 为什么不是 `content/post/**`：文章目录是自动识别的，写死 `post` 会让 `content/blog/` 这类站点永远不触发。用 `content/**` 既不漏，也不会被无关提交反复触发。

### 4. 提交并做一次演练

将插件提交、推送到 GitHub。第一次安装**不会推送历史文章**。

进入博客仓库的 `Actions → BlogsClub 推送 → Run workflow`：

1. `mode` 选 `single`；
2. `article` 填一篇**已发布**文章的完整路径，例如 `content/post/hello.md`；
3. **保持 `dry_run` 勾选**，运行。

这次只预览，**不会向 BlogsClub 发送请求**。看到绿色完成状态，并确认日志里的标题、链接、日期、摘要正确即可。

再运行一次同样的单篇，**取消 `dry_run`**：返回 `inserted` 表示已入库、等待审核；返回 `skipped` 表示 BlogsClub 已有此链接，同样属于成功。

## 日常使用

安装完成后，不需要再手动运行：

```text
新增 content/post/hello.md → 提交 → git push → 自动推送
```

插件只处理本次 push 中**新增**的 `.md` 文章，并自动：

1. 排除草稿、未来日期文章、栏目 `_index.md`；
2. 从 Hugo 读取标题、日期和实际 permalink；
3. 读取 `description` 作为摘要，超长标题/摘要截为 200 字；
4. 按 BC-PUSH-V2 对最终请求体签名，每篇单独推送；
5. 识别“新入库 / 重复跳过 / 被拒绝 / 请求失败”，网络及 5xx、429 自动重试；
6. 在 Actions 日志与 Summary 里给出每篇结果。

### 修改、删除与定时发布

| 操作 | 结果 |
|---|---|
| 修改旧文章或 `lastmod` | 不重复推送 |
| 删除文章 | 不推送 |
| 改文章文件名或移动目录 | 按新增处理；链接未变时通常被 BlogsClub 判为重复 |
| `draft: true` | 跳过 |
| 发布时间在将来 | 本次跳过，**到点不会自动补推**；之后手动补推 |
| 同时新增多篇 | 全部逐篇处理，不因 10 篇批量接口上限而漏推 |
| 第一次安装、强制推送、历史被改写 | 安全跳过；不会把整个博客当新文章推送 |

## 手动补推

`Actions → BlogsClub 推送 → Run workflow`：

| 想做的事 | 选择 | 填写 |
|---|---|---|
| 补一篇 | `single` | `article` 填 `content/post/你的文章.md` |
| 补历史 | `all` | `limit` 本次篇数，默认 10 |
| 只看不发 | 任意 | 勾选 `dry_run` |

- `all` 按发布时间从旧到新处理，可重复运行；已入库的会被判为 `skipped`。
- 失败的文章之后可用 `single` 补推。
- 插件不创建状态文件，去重依赖 Git 新增记录与 BlogsClub 的链接判重。
- 日常新增文章**不需要**手动运行，`git push` 已自动触发。

## 文章目录不是 `content/post/`？

插件会优先识别常见的 `post / posts / blog / articles`，且支持子目录。只有一个 Hugo 内容栏目时也会自动采用它。

如果站点有多个可能的文章栏目，插件会停止并提示，而不是乱推。在插件的 `env` 中明确指定：

```yaml
jobs:
  push:
    runs-on: ubuntu-latest
    env:
      SECTION: blog        # ← 加这一行，值是你的 Hugo section 名
```

这里的 `blog` 是 Hugo 的 **section**，对应 `content/blog/`。你的文章 front matter 不需要添加任何新字段。

## 常见问题

**Action 显示成功，为什么没推历史文章？**  
这是默认保护，不是故障。新装插件只推安装后新增的文章；需要历史文章时用 `all`。

**为什么没看到 BlogsClub 的 Action？**  
GitHub 只发现默认分支 `.github/workflows/` 下的 workflow。确认插件路径与文件名、提交已推送、Actions 已启用。

**HTTP 401 / 403？**  
检查两个 Secret 的**名称**与值，以及 PushKey 是否有多余空格或换行。密钥无效时不会反复重试。

**日志提示找不到 Hugo 文章？**  
检查 `SECTION` 是否与实际目录一致、文章是否为 `.md` 正文页、是否有标题和有效 `date`，以及站点能否在本机运行 `hugo list all`。

**推送成功但链接暂时打不开？**  
Actions 与 Vercel 等部署是并行流程，推送可能早于部署完成。插件不会修改部署配置，也不以部署成功作为推送前置条件。

**提示 Hugo 配置错误？**  
先修复 Hugo 本身的报错；插件依赖 Hugo 的元数据，不会绕过站点的构建规则。

**如何升级或卸载？**  
升级：用新版 `blogsclub-push.yml` 替换旧文件并提交。卸载：删除该文件即可；两个 Secret 也可在仓库设置里删除。不会影响文章和网站。

## 安全与许可

- PushKey 只从 GitHub Secrets 进入临时进程环境，**不写入插件**、不进入 Git 历史、不打印到日志。
- 只申请 `contents: read`，不提交、不推送、不修改博客文件。
- 完整 Python 逻辑内嵌在插件中，运行前在 GitHub 临时目录展开，运行结束即删除；没有第三方 Python 包。
- 插件依赖 `actions/checkout@v4`、`actions/setup-python@v5`、`peaceiris/actions-hugo@v3` 获取仓库、Python 与 Hugo。
- 本插件不是 BlogsClub 官方产品；接口与额度以 BlogsClub 实际规则为准。
- 许可证：[MIT](LICENSE)。作者：Victor Rim。

欢迎通过 [Issue](https://github.com/renvictor855/bc-push-hugo/issues) 反馈 Hugo 版本、主题或目录结构的兼容问题。

---

## 附录：给维护者

普通使用者只需要上面的内容，本节可跳过。

| 文件 | 用途 |
|---|---|
| `blogsclub-push.yml` | **发布物**，唯一需要分发的插件文件 |
| `.dev/push_core.py` | 可读的 Python 源码 |
| `.dev/plugin.template.yml` | 插件外壳模板 |
| `.dev/build_plugin.py` | 把源码嵌入模板，生成发布物 |
| `tests/test_push.py` | 70 个测试，直接针对发布物运行 |
| `.dev/check_plugin.py` | 端到端自检：按 README 装一遍并验证行为 |
| `.github/workflows/test.yml` | CI：Python 3.10–3.13 矩阵 + 端到端演练 |

修改流程：

```bash
# 1. 改 .dev/push_core.py 或 .dev/plugin.template.yml
# 2. 重新生成发布物
python .dev/build_plugin.py
# 3. 测试（会解析发布物，确保测的是真正分发的文件）
python -m unittest discover -s tests
```

设计取舍记录：

- **零状态文件**：用 `git diff --diff-filter=A` 判断新增，避免状态回写触发部署平台重建。
- **零 URL 猜测**：链接一律取 `hugo list all` 的 `permalink`，因此不依赖 `slug`、`url`、`permalinks` 的具体写法。
- **默认不推历史**：首次 push、新分支、force push、rebase 时 `before` 不可用，一律按基线处理。
- **不切断批量**：增量推送不设 10 篇上限，避免一次 push 多篇时永久漏推；仅 `all` 默认每批 10 篇。
- **只识别唯一目录**：多栏目歧义时停止并提示，宁可让用户填一次 `SECTION`，也不冒推错内容的风险。
