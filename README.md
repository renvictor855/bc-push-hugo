# bc-push-hugo

把 **Hugo** 博客的新文章自动推送到 [BlogsClub](https://www.blogsclub.org/) 的 GitHub Action。

零配置、零依赖、不改你的仓库。装上之后，你照常用 Markdown 写文章、`git push`，剩下的它做。

```yaml
# 完整的接入代码就这么多
- uses: renvictor855/bc-push-hugo@v1
  with:
    push-id: ${{ secrets.BLOGSCLUB_PUSH_ID }}
    push-key: ${{ secrets.BLOGSCLUB_PUSH_KEY }}
```

---

## 为什么是「零配置」

大多数同类工具需要你告诉它：站点地址是什么、内容放在哪个目录、URL 怎么拼、slug 怎么转换。

这个 Action **一个都不用填**。它直接问 Hugo：

| 它需要知道 | 怎么得到 |
|---|---|
| 站点地址 | `hugo config` 读 `baseURL` |
| 文章在哪 | `hugo list all` 自己认 `kind=page` 的内容页 |
| 每篇文章的链接 | **`hugo list all` 输出的 `permalink`** |
| 发布时间、草稿状态 | 同上 |

最后一条是这个项目最关键的地方。别人的做法是「按框架规则推算 URL」，比如把文件名转小写、空格换连字符。问题是 Hugo 的规则比这复杂得多：

- 你在 `hugo.yaml` 写了 `permalinks.post = /p/:slug/`，那 `:slug` 取什么？
- 文章写了 `url: /p/xxx` 时，`url` 优先，`permalinks` 失效
- 两个都没写时，Hugo 会拿 **title** 当 slug —— 中文标题会变成 `%E9%BB%91%E9%A9%AC` 这样的百分号编码，**文件名完全不起作用**

最后这条是实测出来的（在 Hugo 0.163 上验证）。任何「按文件名推算」的实现，在这种情况下一律会推出死链。

而 `hugo list all` 输出的是 Hugo **构建时真正使用的** permalink。所以：

> 推给 BlogsClub 的链接，和访客点开的链接，永远是同一个字符串。

这不是「更准一点」，而是**不存在猜错的可能**。

## 和 upxuu/bcpush 的区别

[upxuu/bcpush](https://github.com/upxuu/bcpush) 是 Astro 版，思路很好（单文件、零依赖），这个项目受它启发。主要差异：

| | upxuu/bcpush（Astro） | bc-push-hugo（Hugo） |
|---|---|---|
| 接入方式 | 复制约 400 行 YAML 到你的仓库 | `uses:` 一行引用 |
| 配置项 | 站点地址、内容 glob、URL 模板、slug 策略等 8+ 项 | **0 项** |
| 链接来源 | 用 `github-slugger` **近似** Astro 规则 | Hugo 自己算出的真实 permalink |
| 已知局限 | 作者注明「装了 github-slugger 才完全一致」 | 无此类局限 |
| 代码结构 | 脚本内嵌在 workflow 里 | 独立模块 + 57 个测试 |
| 许可证 | 未指定 | MIT |

如果你的站点是 Astro，用他那个；是 Hugo，用这个。

---

## 快速开始

### 第 1 步：拿凭证

登录 BlogsClub 后台，创建推送凭证，记下 **PushID** 和 **PushKey**。

> **IP 白名单一定要留空。** GitHub Actions 的出口 IP 每次运行都可能变，填了固定 IP 会导致随机失败，而且极难排查。

### 第 2 步：存进 Secrets

打开你的博客仓库：

```
Settings → Secrets and variables → Actions → New repository secret
```

添加两个：

| Name | Secret |
|---|---|
| `BLOGSCLUB_PUSH_ID` | 你的 PushID |
| `BLOGSCLUB_PUSH_KEY` | 你的 PushKey |

PushKey 从此只存在于 GitHub 的加密存储里，不会出现在任何代码、日志或命令行参数中。

### 第 3 步：加一个 workflow

在你的博客仓库里新建 `.github/workflows/blogsclub.yml`：

```yaml
name: BlogsClub 推送

on:
  push:
    branches: [main]
    paths:
      - 'content/post/**.md'    # ← 改成你的文章目录

  workflow_dispatch:
    inputs:
      mode:
        description: 'auto=只推新增 / single=推单篇 / all=补推历史'
        type: choice
        options: [auto, single, all]
        default: auto
      article:
        description: 'mode=single 时的路径，如 content/post/hello.md'
        required: false
        default: ''
      limit:
        description: '本次最多推几篇（留空=all 模式默认 10）'
        required: false
        default: ''
      dry-run:
        description: '只演练，不发请求'
        type: boolean
        default: false

permissions:
  contents: read

concurrency:
  group: blogsclub-push
  cancel-in-progress: false

jobs:
  push:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0        # ← 必须！否则无法判断哪些是新增文章

      - uses: renvictor855/bc-push-hugo@v1
        with:
          push-id: ${{ secrets.BLOGSCLUB_PUSH_ID }}
          push-key: ${{ secrets.BLOGSCLUB_PUSH_KEY }}
          mode: ${{ inputs.mode || 'auto' }}
          article: ${{ inputs.article }}
          limit: ${{ inputs.limit }}
          dry-run: ${{ inputs.dry-run && 'true' || 'false' }}
```

两个地方容易踩：

- **`fetch-depth: 0` 不能省。** 默认的浅克隆只有 1 个提交，Action 找不到「上一次的提交」，就无从判断哪些文件是新增的。
- **`paths` 要改成你自己的文章目录。** 如果你用 `content/posts/` 或 `content/blog/`，这里和下面的 `section` 都要跟着改。

### 第 4 步：先试运行

Actions 页面 → 左侧选 `BlogsClub 推送` → `Run workflow`：

- `mode` 选 `auto`
- `dry-run` **勾上**

跑完点开这次运行，Summary 里会列出每篇文章将要发送的标题、链接、日期，以及完整的待签名字符串。

**这一步不会发出任何真实请求。** 请确认：

1. 链接能正常打开（复制到浏览器试一下）
2. 标题和摘要没有乱码

### 第 5 步：正式启用

回到 `Run workflow`，这次 **不勾** `dry-run`。

看到 `inserted` 或 `skipped` 就成功了。从此每次 push 新文章都会自动推送。

---

## 日常使用

| 场景 | 操作 |
|---|---|
| 新文章自动推送 | 什么都不用做，`git push` 即可 |
| 补推漏掉的一篇 | Actions → Run workflow → `mode=single`，填 `content/post/xxx.md` |
| 补推全部历史 | `mode=all`，每次推 10 篇，重复运行直到推完 |
| 只想看看会发什么 | 勾上 `dry-run` |
| 文章目录是 `content/blog` | 建 workflow 时设 `section: blog`，`paths` 同步改 |

## 工作规则

### 什么算「新文章」

本次 push 中，`content/<section>/` 下**新增**的 `.md` 文件。

- 修改旧文章 → **不推**（包括只改 `lastmod`）
- 改文件名 / 移动位置 → 按「删除 + 新增」处理，会推一次（BlogsClub 端会按链接去重，报 `skipped`）

### 这些会被跳过

| 情况 | 说明 |
|---|---|
| `draft: true` | 草稿 |
| 发布时间晚于当前 | `publishDate` 优先，没写就看 `date` |
| 缺标题 / 缺链接 | 无法推送 |
| 域名与 `baseURL` 不符 | 防止推出站外链接 |

跳过不消耗额度。

### 基线保护（重要）

以下四种情况，`before` 提交不可用，`git diff` 会退化成「所有文件都是新增」。如果不拦，**一次就把整个仓库的历史文章全推上去**：

1. 首次 push
2. 新建分支
3. 强制推送（force push）
4. rebase

这个 Action 会识别出这四种情况，**按基线处理，一篇都不推**。需要补历史，请显式用 `mode=all`。

### 未来日期的文章

push 时还没到发布时间，会被跳过。**到点后不会自动补推**（本项目不含定时任务）。到时间后手动跑一次 `mode=single` 或 `mode=all` 即可。

### 失败重试

- 网络错误、HTTP 429、5xx → 退避重试，最多 3 次（2s / 4s）
- HTTP 401 / 403 → **不重试**，直接失败（凭证或签名问题，重试只会浪费额度）
- HTTP 400 → 不重试（请求参数有问题）

### 结果判定

不只看 HTTP 200。会解析响应体里的 `code` 和 `details[].status`，区分四种结果：

| 结果 | 含义 | 算成功 |
|---|---|---|
| `inserted` | 已入库，等待审核 | ✅ |
| `skipped` | 重复，BlogsClub 已存在 | ✅ |
| `rejected` | 被拒绝（如域名不符） | ❌ |
| `failed` | 请求失败、签名错误、响应异常 | ❌ |

只有全部 `inserted` / `skipped` 才返回退出码 0。

---

## 输入参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `push-id` | 必填 | BlogsClub PushID |
| `push-key` | 必填 | BlogsClub PushKey |
| `mode` | `auto` | `auto` / `single` / `all` |
| `article` | 空 | `mode=single` 时的文章路径 |
| `section` | `post` | 文章目录名，即 `content/<section>/` |
| `limit` | 空 | 本次最多几篇。空 = auto/single 不限，all 默认 10 |
| `date-mode` | `human` | `date` 格式：`human` / `iso` / `unix` |
| `hugo-version` | `latest` | 要安装的 Hugo 版本。留空 = 不安装 |
| `dry-run` | `false` | 只演练不发请求 |

**输出**：`summary`（如 `inserted:1,skipped:0`）、`exit-code`

## 命令行用法

不想用 Action 也可以本地跑：

```bash
export BLOGSCLUB_PUSH_ID='你的ID'
export BLOGSCLUB_PUSH_KEY='你的KEY'

# 看看会发什么（不发请求）
python push.py --single content/post/hello.md --dry-run

# 真推一篇
python push.py --single content/post/hello.md

# 补推历史，按时间升序，每批 10 篇
python push.py --all --limit 10

# 推某两个提交之间新增的文章
python push.py --auto --before HEAD~5 --after HEAD
```

其他参数：`--section`、`--date-mode`、`--base-url`、`--retries`、`--api-url`（调试时可指向本地服务）。

## 排查

<details>
<summary><b>报错「找不到 hugo 命令」</b></summary>

把 `hugo-version` 设为 `latest` 或你使用的版本，Action 会自动安装。如果环境里已有 hugo，把它设成空字符串跳过安装。
</details>

<details>
<summary><b>报错 HTTP 401</b></summary>

1. 确认 Secrets 名称拼写正确（`BLOGSCLUB_PUSH_ID` / `BLOGSCLUB_PUSH_KEY`）
2. 确认 PushKey 没有多余的空格或换行
3. 如果推送报「时间戳超出范围」，是 runner 时钟偏差，重新运行即可

用 `dry-run` 跑一次，能读到凭证就说明 Secrets 没问题，问题在凭证本身。
</details>

<details>
<summary><b>提示「找不到 before 提交」</b></summary>

`actions/checkout` 少了 `fetch-depth: 0`，浅克隆导致历史不全。
</details>

<details>
<summary><b>什么都没推</b></summary>

依次检查：

1. 改动的是不是 `content/<section>/` 下的 **`.md` 文件**
2. 是不是**新增**而不是修改
3. `on.push.paths` 有没有把它排除
4. 是不是刚好处在「基线保护」状态（首次 push / 新分支 / force push）
</details>

<details>
<summary><b>文章推了但链接打不开</b></summary>

通常是站点还没部署完，等一会儿。如果持续 404，用 `dry-run` 看输出的链接，和 Hugo 构建出来的 `public/` 目录比对一下。
</details>

<details>
<summary><b>想用别的博客框架</b></summary>

这个版本只支持 Hugo，因为元数据全部来自 `hugo list all`。换框架需要改 `push.py` 里的 `hugo_list_all()` 和 `hugo_base_url()` 两个函数，签名、重试、结果判定部分可以原样复用。
</details>

## 安全

- PushKey 通过环境变量传入，**不接受命令行参数**（避免出现在 shell 历史和进程列表）
- `dry-run` 用占位密钥计算签名，输出的签名无法用于真实请求
- 日志从不打印密钥；`Authorization` 头只显示结构，不显示内容
- Action 只需要 `contents: read` 权限，不写仓库、不提交文件

## 开发

```bash
# 跑测试（需要 git 与 hugo；无需安装任何依赖）
python -m unittest discover -s tests -v
```

测试覆盖：签名可复现性、四种响应判定、重试策略、front matter 解析、日期时区、截断、域名校验，以及在真实 git 仓库上验证基线保护与增量识别。

```
action.yml       # Action 定义（必须在仓库根目录，GitHub 只认这个位置）
push.py          # 核心逻辑，只依赖标准库
examples/
  blogsclub.yml  # 可直接复制的 workflow 模板
tests/
  test_push.py   # 57 个测试
```

## 许可

[MIT](LICENSE)

---

如果这个 Action 帮到了你，欢迎在 BlogsClub 上给我点个赞。发现问题请开 [Issue](https://github.com/renvictor855/bc-push-hugo/issues)。
