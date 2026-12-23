# Spex — 规格驱动开发的 Skill 与命令行工具

## 什么是 Spex？

Spex，发音 /speks/，是一个 Coding Agent 的 skill 和命令行程序，用规格驱动的方式组织软件开发、独立文档、调研和其他本地交付。

它的核心目标是帮助你以规格驱动的方式进行开发——先定义要做什么（create），再一步步实现（apply），最后合并结果（merge）。

### 几个关键术语

- **SDD（Spec-Driven Development）**：规格驱动开发，核心理念是"先想清楚再做" —— 在 spec 文档中记录需求、设计决策和实施步骤，再动手写代码。
- **Spec（规格）**：一个功能或需求的完整设计产物，包含需求描述、技术方案和开发步骤。
- **Coding Agent**：AI 编程助手，可以用自然语言描述需求并自动生成代码。例如 Claude Code、Cursor、Windsurf、Cline 等。

### 全流程三步走

```bash
/spex create [需求]    →  创建规格文档（spec.md + todo.json）
/spex apply [spec]    →  按步骤逐步实现
/spex merge [spec]    →  合并完成的开发分支（自动归档）
```

---

## 5 分钟快速体验

假设你要给项目添加一个"用户登录"功能，以下是用 Spex 完成开发的完整流程。

### 第一步：创建规格

在 Coding Agent 中输入：

```bash
/spex create 添加用户登录功能，支持邮箱和密码登录，登录成功后返回 JWT token
```

Spex 会帮你生成三个文件：

- `spec.md` — 规格文档，包含需求分析、技术方案设计、文件变更计划。
- `todo.json` — 开发步骤列表，每个步骤包含步骤 ID、步骤名称和详细描述。
- `meta.json` — 规格元数据（原始提示词、规格名称、分支信息、作者身份等）。其中作者姓名和邮箱用于提交的作者标识。

用 `spex show` 可以查看刚刚生成的规格内容。

### 第二步：开发

在 Coding Agent 中输入：

```bash
/spex apply
```

Spex 会：

1. 自动创建一个 `spex/add-user-login` 的开发分支。
2. 按 `todo.json` 中的步骤逐一执行。
3. 每完成一个步骤，自动创建一个 git 提交。
4. 如果中途被打断（断网、Token 限流、需要切换任务），下次运行 `/spex apply` 时会自动从断点继续。

### 第三步：合并

在 Coding Agent 中输入：

```bash
/spex merge
```

Spex 会将已完成的开发分支合并到该 spec 的目标分支，并默认归档 spec。

这就是 Spex 的核心流程：**create → apply → merge**。

---

## 安装

### 通过 skills.sh 安装

[skills.sh](https://www.skills.sh/) 提供 skill 的一键安装。使用 `skills` 命令行工具即可安装：

```bash
npx skills add jiangxin/spex
```

或者通过完整的仓库 URL：

```bash
npx skills add https://github.com/jiangxin/spex
```

当安装量达到一定数量后，spex 会被收录到 [skills.sh](https://www.skills.sh/)，届时可以直接搜索安装。

### 项目结构

安装完成后，skill 文件组织在 `skills/spex/` 目录下：

```
spex/
├── skills/
│   └── spex/
│       ├── SKILL.md          ← skill 入口文件
│       ├── commands/         ← 子命令
│       ├── scripts/          ← 可执行脚本
│       ├── templates/        ← 模板文件
│       └── references/       ← 参考文档
├── README.md
├── README.zh.md
├── pyproject.toml
├── tests/
└── ...
```

### 安装后初始化

打开 Coding Agent 工具，输入 `/spex init`。这将会：

1. 创建 `~/.spex.toml` 配置文件。
2. 在 `~/.spex/` 目录下初始化规格存储目录。
3. 同步模板文件。
4. 将 spex 命令行工具安装（链接）到 `~/.local/bin/` 下。

---

## 使用 /spex 技能完成开发

在 Coding Agent 中，输入以 `/spex` 开头的命令来调用 spex 技能。

技能文件的 YAML front-matter 中定义了 spex 仅允许用户显式触发——大模型不会自行调用，对 Coding Agent 工具零影响。如下：

```yaml
---
name: spex
disable-model-invocation: true
... ...
---
```

### 主要命令

- **`/spex create [需求]`** - 将你的需求转换为 spec 文档。Spex 会分析需求，生成 `spec.md`（规格文档）和 `todo.json`（开发步骤列表）。创建完成后可以用 `spex show` 查看。

- **`/spex modify [spec-name] [变更]`** - 修改已有 spec，并按需调整剩余计划。

- **`/spex review-plan [spec-name] [评审重点]`** - 评审规格和开发计划，检查需求覆盖、依赖顺序、步骤大小和验收条件。评审全程只读，采纳意见时可手动执行建议的 `/spex modify` 命令。
- **`/spex export`** - 导出原生 Spex 规格，或准备外部 SDD 规格并重新规划任务后导出。[导出示例](#spex-export)

- **`/spex apply [spec-name]`** - 开始按步骤实施开发。默认以 `meta.branch`（创建 spec 时记录的项目主干）为起点创建 `spex/` 本地分支，而不是当前 HEAD。开发过程中可以用 `spex list` 命令行查看进度。

- **`/spex apply-one-step [spec-name]`** - 与 `/spex apply` 相同，但每次只执行一个步骤。适合需要逐步精细控制的场景。

- **`/spex merge [spec-name] [--dry-run | -n] [--no-archive]`** - 选择已完成的 spec，将其开发分支合并到目标分支。默认归档。

- 启用分支管理后，**`/spex create`** 会在需要时切换到配置的 `main_branch_name`。如果工作树有未提交的变更，就会报告受影响的路径，并在切换前停止。

---

## 使用 spex 命令行

Skill 安装完毕后，在 Coding Agent 中执行 `/spex init` 即可完成配置并将 CLI 符号链接到 `~/.local/bin/`——确保该路径在 PATH 中。

**注意**：Spex 命令行工具支持 Python 3.9+，运行时仅使用标准库。建议使用 Python 3.11+ 以获得完整的 TOML 支持。

### spex init

除了执行与 `/spex init` 技能命令相同的设置之外，还支持以路径为参数，在指定仓库的根目录下创建 `.spex.toml` 和本地 `.spex/` 目录。

### spex config

显示 Spex 配置，包括 Git 信息、路径、配置文件列表和选中的存储目录。

```
── Git ───────────────────────────────────────────
  branch     = master
  remote_url =
  user_name  = Jiang Xin
  user_email = zhiyou.jx@alibaba-inc.com

── Paths ─────────────────────────────────────────
  cwd           = /Users/jiangxin/work/ai-native/spex
  top_workdir   = /Users/jiangxin/work/ai-native/spex
  main_worktree = /Users/jiangxin/work/ai-native/spex
  spex_root     = /Users/jiangxin/work/.spex

── Config ────────────────────────────────────────
  spex_root         = .spex
  branch_management = true
  main_branch_name  =
  submit_method     = merge
  step_review       = true
  save_spec_versions = true

── Config Files ──────────────────────────────────
  /Users/jiangxin/work/ai-native/spex/.spex.toml
  /Users/jiangxin/.spex.toml
```

配置文件按优先级从高到低排列。Spex 只使用一个存储目录来存放规格、自定义模板和 hooks。

在 `.spex.toml` 的 `[spex]` 表中设置 `save_spec_versions = false`，
可关闭创建和修改时的编号快照。默认值为 `true`。关闭后保留已有历史，
也不会创建 `versions/` 目录。规格版本号继续递增，重新开启后按实际
版本号保存后续发布。恢复时沿用中断的发布所记录的设置。

### spex list

默认列出活动 spec，包括已完成但尚未归档的条目。在仓库内执行时只显示
关联到该仓库的 spec。在仓库外或使用 `--all-projects` 时，显示所选存储根中
所有项目的 spec。

```bash
spex list                    # 当前仓库的 specs
spex list -v                 # 增加元信息与下一步
spex list -vv                # 增加 worktree 信息与各步骤状态
spex list --archives         # 已归档的 specs
spex list --all-projects     # 所有项目的 specs
spex list --must-undone      # 尚未完成的 specs
spex list --json             # stdout 输出 {spec_name, spec_path} 数组（无匹配 → [] 且 exit 0）
spex list --json --details   # JSON 数组中加入元信息、进度与下一步
```

默认表格视图中，每行在进度计数与名称之间显示方括号包裹的任务模式（`[software]` 或 `[general]`）；详细行（`-v`、`-vv` 与 `spex show --list`）则把 `[task_mode]` 追加到标题行末尾。`-v` 会在每个 spec 下增加元信息块：创建时间、项目 workdir、基线分支、spex 分支与下一步；`-vv` 还会显示 linked worktree 以及每个步骤的状态。`--json` 默认保持稳定的 `{spec_name, spec_path}` 形状；`--details` 以 `spex show --json` 使用的字段扩展每一项（不含 `steps` 数组），且必须与 `--json` 一起使用。

### spex show

显示给定 spec 的详细需求设计和开发步骤规划。

```bash
spex show [spec-name]         # 详细视图
spex show [spec-name] --list  # 简洁列表视图（与 -vv 布局一致，但不含规格正文）
spex show [spec-name] --json  # stdout 输出机器可读的 summary 与 steps
```

详细视图开头是元信息块：任务模式、描述、spec 路径、创建时间、项目 workdir、基线分支、spex 分支、生命周期（active 或 archived）、是否启用 linked worktree 以及 worktree 路径。`Next:` 行以 `step-N/total` 指出第一个未完成的步骤，否则显示 `Completed` 或 `No tasks`。

`spex list -vv` 和 `spex show` 显示步骤状态、已有的提交标题和累计执行时长，例如 `[In progress | 3m 05s]`。没有计时记录的步骤省略时长和完成日期。执行会话渲染任务提示词时开始计时，持锁等待也计入时长。释放执行锁时，未完成的步骤暂停计时，再次执行时继续累计。暂停时会保留已有的 `Commit pending` 或 `Review pending` 阶段。

意外中断后，显示的时长可能持续增长到恢复时。Spex 根据最后一次活动记录估算停止时间，用 `~` 标记估算值，可能少计该次活动之后的工作。刷新显示不会更新计时记录。JSON 输出保留原有的状态和时间戳。

`--json` 输出元信息 summary（含 `next_step`），并附带 `steps` 数组，逐项给出 `id`、`name`、`status`、`commit_title` 与 `completed_at`。`--json` 与 `--list` 互斥；`--json` 与 `--list` 的输出都不会分页。

当 stdout 是 TTY 时，详细视图会把 `$PAGER` 作为 argv 启动（默认 `less -R`），而不是通过 `/bin/sh -c`。设置 `PAGER=cat` 可关闭分页。`PAGER` 中的 shell 元字符不会被解释。

### spex open

打开某个 spec 目录，或者在没有选择具体 spec 时，打开 spex_root 目录。

```bash
spex open [spec-name]
spex open [spec-name] --run "ls -la"
```

`--run COMMAND` 在 spec 目录中以 argv 执行 `COMMAND`，而不是通过 `/bin/sh -c`。管道和 `&&` 不会隐式生效；需要 shell 时请使用 `sh -c '...'`。

### spex export

使用 `--candidate` 导出原生 Spex 目录，保留现有 TODO。导出会过滤
历史版本、日志、准备标记等内部文件。

```bash
spex export --candidate .spex/specs/example output
spex export --candidate .spex/specs/example output/
spex export --candidate .spex/specs/example output.zip
spex export --candidate .spex/specs/example --json output.tar.gz
```

`output` 会创建 `output/example/`。以斜杠结尾时直接写入不存在或为空的
目标目录。压缩包以规格名作为唯一顶层目录。发布时用 `--json` 可获取
`spec_name`、`output_path` 和 `format`。

使用 skill 准备并发布外部规格。文件路径相对于 `--source-dir`。

```text
/spex export --source-dir ./external --name example --spec requirements.md --document plan.md --task tasks.md --asset images example.zip
```

手动调用时，从准备结果 JSON 读取 `candidate_path`，按请求核对
`task_source` 和预览中的 `files` 清单。如果 `task_status` 为 `missing`
或 `invalid`，渲染候选包的 `create-todo` 提示词，再用 `todo-helper`
提交任务清单，随后发布。

```bash
spex export --prepare --source-dir ./external --name example --spec requirements.md --task-mode software
# 将 candidate_path 设为准备结果返回的绝对路径。
spex export --candidate "$candidate_path" --preview --json -- example.zip
# 任务缺失或无效时，执行导出 SOP 中的任务规划步骤。
spex export --candidate "$candidate_path" example.zip
```

代码交付使用 `--task-mode software`，其他交付物使用 `--task-mode general`。
在目标工作区运行准备命令，并配置 Git 的 `user.name` 和 `user.email`。
Spex 保存解析出的项目名和远程地址。没有配置远程地址时保存空字符串。
开发基线默认使用工作区当前分支。可用 `--branch <baseline-branch>` 覆盖。
如果处于 detached HEAD 状态，需切换到分支或显式指定基线。

使用 `--document` 收录 Markdown 设计文档，使用 `--asset` 收录附件。
有效的 `--task` 文件按原内容复制。名为 `todo.json` 的文件放在包根目录，
其他有效任务文件放在 `tasks/` 下。任务缺失或无效时生成 `todo.json`。
`meta.json` 的 `task` 字段记录最终包内路径。

### spex archive

归档已完成的 specs（或从 archives 恢复）。机器可读结果请用 `--json`
（stdout：`dry_run` + `results[]`）；人类可读日志仍走 stderr。
若 spec 的 `meta.spex_worktree` 非空，归档前会删除对应 linked
worktree（不会删除 `spex/*` 分支）。

```bash
spex archive --json                     # 归档已完成的 specs
spex archive <spec> --json              # 按名称归档单个 spec
spex archive --json --dry-run           # 仅预览，不移动
spex archive <spec> --json --restore
```

### spex merge

将 spec 的开发分支合并到 `meta.branch`。如果 spec 没有记录基线分支，
则使用仓库的默认分支。Slash 命令从已完成的 spec 中选择。CLI 直接解析
传入的名称，优先使用精确匹配，其次使用子串匹配。省略名称时，CLI 从
已完成且已记录开发分支的 spec 中选择。

用 `--dry-run`（或 `-n`）预览合并，用 `--no-archive` 跳过自动归档。
CLI 将错误输出到 stderr，预览或合并结果以 JSON 返回。

---

## 为什么选择 Spex？

在 Spex 之前，社区已经有了不少规格驱动开发的工具，如 OpenSpec 和 spec-kit。那为什么还要再造一个？因为在实践中采用 SDD 范式时，会暴露出现有工具未能解决的痛点。

### 1. 长程任务中断恢复

一个复杂的需求开发，可能需要数十个开发步骤。执行中断的情况很多：断网、Token 限流、Agent 上下文溢出等等。你需要能够随时终止，并在断点处继续。

Spex 本身使用 SDD 模式开发，下面的输出是使用 `spex list --archives` 命令显示已归档的 specs。可以看出一些需求的开发步骤达到甚至超过 10 个：

```
📦   (8/8) 2026-06-16-17-16-improve-test-coverage  Improve test coverage by a...
📦 (10/10) 2026-06-15-11-47-rename-topic-to-spec   Normalize terminology: ren...
📦   (4/4) 2026-06-15-17-45-support-unborn-branch  Support unborn branch stat...
```

其中 `(10/10)` 表示共 10 个步骤，全部完成。Spex 把每一步的进度记录在 `todo.json` 中，随时可以暂停、恢复。

正如 Anthropic 的博客（[Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)）指出的那样，相比 Markdown，大模型不太容易对 JSON 文件进行不当的修改或覆盖，因此 JSON 是跟踪开发步骤更好的格式。但随之出现了新问题：大模型直接修改 `todo.json` 时，倾向于将步骤描述压缩为简短的单行摘要，而非提供必要的多行 Markdown 上下文，导致细节缺失和代码生成不稳定。

开发过程中尝试了其他格式的中间文件，例如 XML 格式，虽然可以生成多行 Markdown 文本作为步骤描述，但 XML 中的字符转码增加了复杂度。最终的方案是开发了 `spex todo-helper` 助手程序，在为 `todo.json` 添加新步骤时使用 heredoc 方式提供多行的详细开发步骤。例如大模型使用如下命令行调用向 `todo.json` 中添加执行步骤：

```bash
$ spex todo-helper append "$spec_name" \
  --step-name "Short description" --details-from-stdin <<'DETAILS'
Markdown-formatted description of what this step does,
including file changes, logic, and acceptance criteria.

- Create `src/auth.py` with login endpoint
- Add input validation for email and password
- Write unit tests in `tests/test_auth.py`

**Acceptance criteria**: all tests pass, endpoint returns JWT
DETAILS
```

直接调用 CLI 时，spec 名称放在命令后。`todo-helper`、`review-helper`
和 `prompt` 的 spec 名称放在子命令后，通用 prompt 渲染则放在模板名后。
`run-hook` 的可选 spec 名称放在 hook 名称后。`todo-helper` 接受一种
定位方式，可以使用 spec 名称或 `--todo-file <path>`。
`apply-helper precheck` 和 `complete-step` 等实施命令用 `--name` 选择
spec。`create-helper prepare-spec` 的 `--name` 是新 spec 的短名。
`begin-modify`、`finalize`、`finalize-modify` 和 `rollback-modify` 以位置参数接收已有 spec 的名称。

开启版本保存时，创建成功保存 `versions/1/`，以后每次修改成功都保存对应的编号版本。
各目录保存发布时的 `spec.md`、`meta.json`、`todo.json` 及
`assets/` 下的文件。在 spec 目录内运行 `diff -ru versions/1 versions/2`
即可比较两版。之后的任务进度不会改变已发布版本。

Spex 在临时目录校验版本，再原子安装。如果最终发布失败，按提示执行
仅提交恢复命令。如要在版本安装前放弃修改，持有原 `modify` 锁并通过
`SPEX_SPEC_SESSION` 私下传入凭据，运行
`spex create-helper rollback-modify <spec-name>`。版本安装后，
恢复流程会沿用已有版本。关闭版本保存时，可在 Spex 记录当前发布已提交前
回滚，之后使用仅提交恢复命令完成清理。通知失败不影响发布结果。

### 2. 原子化提交：小步快跑

Small batches（将功能拆分为多个小的开发步骤）是高质量开发的基石。这不是形式主义，而是开源实践和 DevOps 研究共同验证的成熟经验：

- 笔者在 [Git 项目](https://github.com/git/git)中贡献代码超过 10 年，深受社区严格代码评审规范的影响。共识是：每个提交只改一件事，保持在 100 行以内。
- [DORA 2025 年报告](https://dora.dev/research/2025/)发现：引入 Coding Agent 后，开发者倾向于让 AI 一次性生成大量改动，放弃了小批量实践。结果是编码速度提高了，但软件交付的整体效率反而下降。

对比两种开发过程（同样 1500 行代码更改）：

| | 好的开发过程 | 糟糕的开发过程 |
|---|---|---|
| 提交数量 | 20 个提交，每个不超过 100 行 | 1 个提交，1500 行代码 |
| 提交说明示例 | refactor: extract password validator<br>refactor: decouple user auth from session<br>feat: add email login endpoint<br>…… | 完成用户登录功能 |
| 评审时间 | 重构提交 2 分钟审完，逻辑提交逐个审查 | 评审人看了半小时还没理清逻辑 |

使用 Coding Agent 时，大模型很难自觉遵循"每步一提交"的实践。即使明确要求，它们仍然倾向于生成一个包含成百上千行更改的大提交。

Spex 的解法是：`todo.json` 中每个开发步骤包含两个必填字段
`completed_at`（完成时间）和 `commit_title`（提交说明标题）。对编码步骤
（默认），在创建 Git 提交后回填 `commit_title`，再经可选的 code review
后标记步骤完成。

可选逐步字段 `skip_commit`（`false` | `auto` | `true`；默认 `false` /
省略）用于非编码工作：

| `skip_commit` | 行为 |
|---------------|------|
| `false`（默认） | 必须改仓库并 commit；若 `step_review` 允许则进入 review |
| `auto` | 仅当工作区有改动（排除 `$spex_root`）时 commit；仅当产生了 commit 才 review |
| `true` | 工作区必须干净；不 commit，`commit_title` 为空，跳过 review；只设 `completed_at` |

没有逐步的 review 开关。全局 `.spex.toml` 的 `step_review` 仍可对
**已产生 commit** 的步骤跳过 review。脏检测针对**整棵工作区**
（`git status --porcelain`），并排除 `$spex_root` 下路径——不是仅本步
改过的文件。执行 `skip_commit=true` 的步骤前，应保证仓库（排除
`$spex_root`）干净。编码步骤 commit 之后，工作区（排除 `$spex_root`）
也必须干净——残留未提交改动会破坏后续 `true`/`auto` 步骤，因此 apply
SOP 在发现残留时会 STOP。取值只接受 JSON 布尔 `true`/`false` 或小写
字符串 `"false"` | `"auto"` | `"true"`（不接受 `"True"` / `"AUTO"`）。

当 `step_review` 开启且步骤已产生 commit 时，apply 会进入优化后的
Phase 6 review 循环：

1. **第 1 轮始终是 full review**，审查该步骤的 commit。
2. **批量修复（batch fix）**：该轮全部 open findings 由**一个**子
   agent 处理，只跑一组相关 lint/test，只执行一次
   `git commit --amend`——不再按 finding 逐个启动/amend。
3. **仅 minor**：batch fix 成功后直接进入 Phase 7 完成步骤；不启动
   delta review，也不进入第 2 轮 full review。
4. **含 major**：batch fix 后启动一次 **delta review**，只检查修复
   增量。无新 major → 完成；有新 major → 进入下一轮 full review
  （最多三轮 full review，绝不会启动第四轮）。
5. 仅在 amend 成功且 HEAD 校验通过后才标记 finding 完成。
   `step_review=false` 且仍有 open major 时为异常 STOP（不会静默跳过）。

事务提交时按列表顺序分配从 1 开始的整数 ID。Spex 读取旧文件时按位置转换字符串 ID，
并将步骤显示为 `step-<num>/<count>`。编辑或删除步骤时，用 `--id` 传入当前编号。

`todo.json` 示例如下：

```json
[
  {
    "id": 1,
    "name": "Update SKILL.md command routing and tables",
    "details": "Update SKILL.md to make `merge` the primary command...",
    "completed_at": "2026-06-17T12:08:42+08:00",
    "commit_title": "fae3c7c: docs: make merge the primary command..."
  },
  {
    "id": 2,
    "name": "Confirm docs-only checklist",
    "details": "Verify README wording without touching the repo.",
    "completed_at": "2026-06-17T12:20:00+08:00",
    "commit_title": "",
    "skip_commit": "true"
  }
]
```

### 3. 持续修改

用 `/spex modify` 修改 `spec.md` 并调整剩余计划。现有计划仍适用时保留，
可以局部调整时定向编辑，结构或依赖需要变化时重建剩余计划。已完成步骤
保留内容和位置。如果变更会影响已记录 `commit_title` 的未完成步骤的内容
或位置，需先完成该步骤的评审。

### 4. 模板定制

每个团队都有自己的规范：spec 文档的格式、提交说明的风格、代码评审的 checklist 等等。Spex 支持自定义模板——由标准库 Spex 模板引擎渲染的 Markdown 文件（`skills/spex/scripts/template.py`；方言说明见 `skills/spex/templates/AGENTS.md`）。例如，`templates/apply-commit.md` 中的以下片段展示了 `user_name` 和 `user_email` 变量如何控制 git commit 命令：提供这些变量时，`-c` 参数会将提交作者设置为 spec 中指定的身份。

```markdown
{% if user_name and user_email -%}
- Use HereDoc to pass the commit message, and set the author identity
  to `{{ user_name }} <{{ user_email }}>`:

      git -c user.name="{{ user_name }}" \
          -c user.email="{{ user_email }}" \
          commit -F- <<'EOF'
      <commit message>
      EOF
{% else -%}
- Use HereDoc to pass the commit message:

      git commit -F- <<'EOF'
      <commit message>
      EOF
{% endif -%}
```

创建规格时分别使用规格写作提示、规格文档骨架和待办拆分提示。已有的软件规格骨架可以继续使用。

| 软件模式 | 通用模式 | 用途 |
|---|---|---|
| `create-spec.md` | `general-create-spec.md` | 规格写作提示，使用 `prompt_context` 和 `spec_name` |
| `spec-template.md` | `general-spec-template.md` | 规格文档骨架 |
| `create-todo.md` | `general-create-todo.md` | 待办拆分提示，使用落盘的 `spec_content` 和 `spec_name` |

Spex 先在选中的 `spex_root/templates/` 查找对应模式的文件，再回退到同名内置文件。
配置方法见[定制 spex 模板](#定制-spex-模板)，完整文件名见[模板指南](skills/spex/templates/AGENTS.md)。

#### 任务模式

`/spex create` 按最终交付分类。软件变更及其配套文档使用 `software`，
独立文档、调研和其他本地交付使用 `general`。Spex 在 `meta.json` 保存模式。
旧规格默认使用 `software`。主要交付目标改变且需要切换模式时，应创建新规格。

仓库内相对路径以绑定的工作区为基准。仓库外本地产物使用约定的绝对路径或基准目录。
仓库内成果可以提交和评审。只读步骤和仅交付仓库外成果的步骤默认使用
`skip_commit: true`，并要求 Git 工作树干净。

通用步骤同时保存验收证据与完成状态。证据可以是执行成功的命令，也可以是对实际产物的检查。
恢复已提交的步骤时，先核对 HEAD 与记录的提交。修订提交需要对应最终 SHA 的证据。
缺少验收证据或检查失败时，步骤保持未完成。

### 5. 多项目支持

如果你在多个项目中使用 Spex，可以将不同项目的 spec 统一放在同一个 `spex_root` 目录下。每个 spec 的 `meta.json` 记录其归属项目。多项目的 spec 共池开启了一种强大的工作模式：一个 Coding Agent 可以从 spec 池中自主选择 spec，进入对应的工作区进行异步开发。多个 Coding Agent 甚至可以同时并行处理不同项目的 spec。

### 6. 分支管理

同时开发多个需求时，分支管理是个头疼的问题。Spex 默认自动处理：每个 spec 自动创建以 `spex/` 为前缀的独立开发分支，合并时自动归档。同时为分支添加描述（通过 `git config branch.<name>.description`），使合并提交说明中包含需求概述。

新建 spex 分支时以 `meta.branch`（创建 spec 时记录的主干，通常是 `main` / `master`）为起点，而不是当前 HEAD。这样 `/spex apply --all` 或连续 apply 多个 spec 时，不会把上一个 spec 的提交带进下一个分支。若本地缺少该基线分支，Spex 会回退到当前 HEAD 并打出 warning。

在 apply 的 review 循环中，`apply-helper ensure-branch` 会在 review/fix 子 agent 之后重新挂回 spec 分支。若此时处于 detached HEAD，且该提交**不是**目标分支的祖先，ensure-branch 会报错退出并打印 `git branch -f` 恢复提示，而不会静默丢掉 detached 提交。

#### 可选的 Git linked worktree

开启分支管理时，apply 默认在选定的工作区切换到 `spex/<name>`。首次 apply 时可请求专用 worktree，以便 IDE 继续使用原工作区。

```text
/spex apply --worktree <spec_name>
```

行为说明：

| 关注点 | 说明 |
|--------|------|
| 作用范围 | 首次 apply 绑定工作区及执行方式，后续 apply 复用已保存的绑定。 |
| 路径 | `~/.spex/worktree/<仓库 basename>/<spec_name>/`（用户主目录下；目录名 `worktree` 为单数）。与项目 `spex_root` 无关。 |
| Meta | create 记录项目身份。首次 apply 记录 `workdir`，Git 仓库还会记录 `main_worktree`，使用专用 worktree 时记录 `spex_worktree`。 |
| Apply | 创建或复用 worktree；Agent 以 `$spex_worktree` 为编码 `working_directory`。**不**切换用户 IDE 根目录，也不生成多根 workspace。 |
| Merge | 使用已检出目标分支的 worktree。如果目标分支未检出，则使用调用方的 worktree。在后一种情况下，如果有多个 worktree，调用方必须在本地分支上，Spex 会在合并成功后切回该分支。 |
| Archive | 若 `meta.spex_worktree` 非空则删除对应 worktree；仍不自动删除 `spex/*` 分支。 |
| 前提 | 需要 `branch_management = true`。关闭分支管理时不会建 feature 分支，也不会走 spex worktree 路径。 |

已知限制（首期）：

- 忽略文件（`.env`、本地密钥等）与依赖安装**不会**自动同步到 linked worktree——需要时请手动复制或重装。
- IDE 可能仍停在主工作区，而 Agent 在 `$spex_worktree` 中工作（双根）。这是刻意设计；Spex 只约束 Agent 工作目录。
- 仓库 basename 在 `~/.spex/worktree/` 下冲突、以及可配置 worktree 根路径，暂不在首期范围。

Spex 本身即使用 spex skill 开发。以下 `git log --merges` 输出展示了分支描述在合并提交中的呈现方式：

```
59c5929 Merge branch 'spex/merge-as-primary-command'
  * spex/merge-as-primary-command:
  : Make merge the primary command with submit as its alias, updating
  : CLI routing, help text, and documentation
  docs: update READMEs to make merge the primary command
  docs: rename commands/submit.md to commands/merge.md
  docs: make merge the primary command with submit as alias in SKILL.md
```

其中 `:` 开头的行是分支描述，来自 spec 的需求概述。

---

## 更多使用场景

### 将 spec 保存在仓库中

默认情况下 Spex 将 spec 保存在仓库之外（`~/.spex/`）。这样做是因为 spec 会随着开发完成而过时，**代码才是唯一事实**。
传统的工程实践要求写好提交说明，将修改原因（需求）和设计方案写在提交说明中，记录每个代码快照背后的设计考量。
大模型可以通过 `git blame` 追溯任意一行代码到其原始提交，理解每次修改背后的设计考量。

但是，如果你仍然想把 spec 放在仓库里，spex 也支持。你可以在仓库根目录下创建 `.spex.toml` 文件，设置 `spex_root`：

```toml
[spex]
spex_root = ".spex"
```

然后执行 `spex init .`（`.` 指代当前路径），即可在仓库中创建 `.spex` 目录保存生成的规格文档。

**说明**：创建的 `.spex` 目录下包含 `.gitignore` 文件，默认忽略 spec 文件，只将 templates 等文件保存到仓库。

### 配置继承

Spex 从当前目录向上查找 `.spex.toml`；在 Git 链接工作树中运行时，
从主工作树开始。默认继承上级配置文件和 `~/.spex.toml` 中的设置。
在 `[spex]` 下设置 `inherit_config = false`，即可停止继承该文件以上的设置。

Spec 存储目录（`spex_root`）独立查找。每一级有显式配置时，使用指定的目录并按需创建。
没有显式配置时，优先使用该级已存在的 `.spex`，否则继续向上查找。
最后回退到 `~/.spex.toml`，默认使用 `~/.spex`。

### 平台集成：统一管理多仓库的 Spec

将 Spex 集成到开发平台时，通常需要统一管理多个代码仓库的 spec 生成和执行，而不是让每个仓库各自配置。Spex 支持通过环境变量 `SPEX_CONFIG_FILE` 指定配置文件，跳过仓库中的 `.spex.toml`：

```bash
export SPEX_CONFIG_FILE=/path/to/platform-spex.toml
```

这样平台可以统一控制 `spex_root` 位置、模板和 hook，确保所有仓库的 spec 集中存储和统一管理。

与 spec 绑定的运行时日志及辅助文件默认写入 `<spec_dir>/logs/`。
评测工具仍可读取 spec 根目录中的历史日志。
启用调试日志后，设置 `SPEX_LOG_DIR` 可将 CLI 的 `debug.log` 和
`trace.jsonl` 写入同一目录。相对目录以当前工作目录为基准。
工作流锚点和评审状态仍保存在各自的 spec 目录中。

```bash
export SPEX_LOG_DIR=/path/to/trial-logs
```

`SPEX_TRACE_FILE` 优先于配置项 `trace_file`，两者仅覆盖 `trace.jsonl`。
绝对路径直接使用。设置 `SPEX_LOG_DIR` 时，相对路径以该目录为基准。
否则，`SPEX_TRACE_FILE` 相对当前工作目录解析，`trace_file` 相对
`spex_root` 解析。

### 定制 spex 模板

用 `spex config get spex_root` 查看选中的存储目录。从内置目录
[`skills/spex/templates/`](skills/spex/templates/) 复制对应任务模式的模板到
该存储目录的 `templates/` 下，保留文件名。如果 `templates/examples/`
已有副本，也可以从那里复制。编辑 `templates/` 下的副本即可生效。
Spex 查找模板时会跳过 `templates/examples/`，同步内置示例时可能覆盖其中的文件。

定制 `/spex review-plan` 时，将软件规格的内置
[`review-plan.md`](skills/spex/templates/review-plan.md) 或通用规格的内置
[`general-review-plan.md`](skills/spex/templates/general-review-plan.md)
复制到调用项目生效的模板目录。模板可使用 `spec_name`、`task_mode`、
`spec_content`、`todo_json` 和 `prompt_context`（评审重点）。
计划评审从选中的路径读取规格和任务，全程只读，因此不会更新 `templates/examples/`。

### 定制 hook

Spex 支持 pre-action 和 post-action 两种 hook。它们是项目本地的，语义等同于 git hooks：Spex 执行的是 spex_root 中用户提供的脚本，而不是远程代码。

- **pre-action** — 操作执行前触发。返回非零退出码时终止执行，可用于权限检查、环境验证。
- **post-action** — 操作执行后触发。即使失败也不影响已完成的操作，适合通知、遥测、和三方平台同步等。

以下操作会触发 hook：

| 操作 | 事件类型 | pre-action | post-action |
|---|---|---|---|
| `/spex create` | create | 创建 spec 目录后、设计内容前 | 创建完成后 |
| `/spex modify` | modify | 修改 spec 内容前 | 修改完成后 |
| `/spex apply` | apply | 开发步骤执行前 | 所有步骤完成后 |
| `/spex merge` | merge | 合并执行前 | 合并完成后 |

每个 hook 通过 stdin 接收 JSON 格式的事件数据。hook 脚本必须：

- 位于某个 spex_root 下的 `hooks/` 目录中（文件名即为 hook 类型，例如 `pre-action` 或 `post-action`）
- 具有可执行权限
- 不得是解析到该 `hooks/` 目录之外的符号链接
- 不得对其他用户可写（world-writable）

不安全的 hook 会被跳过（视为不存在）并记录警告。

---

## 常见问题

### Python 版本要求

Spex 支持 Python 3.9 及以上版本。在 Python 3.9–3.10 上，内置解析器支持 `[spex]` 等单层表、裸键、单行字符串、布尔值、十进制整数和注释。配置中使用数组、内联表、点分键或多行字符串时，请使用 Python 3.11+。

可用 `python3 --version` 检查版本。macOS 用户可通过 `brew install python` 安装较新版本。

### spex 命令找不到

检查 `~/.local/bin/` 是否在 PATH 中：

```bash
echo $PATH
```

如果没有，在 `~/.zshrc` 或 `~/.bashrc` 中添加：

```bash
export PATH="$HOME/.local/bin:$PATH"
```

然后重新加载配置：`source ~/.zshrc`。

### spec 创建失败怎么办

运行 `spex config` 检查配置。确认 `spex_root` 路径存在且可写。

### 分支冲突如何处理

如果 `/spex apply` 时发现分支名冲突，说明同名的 spec 分支已经存在。你可以：

1. 用 `spex show` 查看该 spec 的当前状态。
2. 用 `/spex apply` 继续开发。
3. 如果不需要旧分支，可以先用 `git branch -D <branch-name>` 删除。

### ensure-branch 拒绝重新挂接怎么办

若 apply 因 `apply-helper ensure-branch` 在 detached HEAD 上失败而停止，说明 Spex 在保护一个还不是 spec 分支祖先的提交（例如在 detached 状态下 amend）。请按报错中的 `git branch -f <spex-branch> <sha>` 提示恢复（或把修复 cherry-pick / 重建到分支上），然后重新运行 `/spex apply`。

### 如何中断和恢复开发

旧版 `todo.json` 即使缺少 `implemented_at` 也无需迁移。
用 `spex list --must-undone-or-locked` 查找可能需要恢复的规格，包括每一步都已记下完成时间的规格。

**先检查锁。** `apply`、`apply-one-step`、`modify` 和 `review-plan`
对同一份规格全程独占同一把 `.spex.lock`，包括等待和委派期间。两次评审也互斥。
`apply --all` 逐份获取和释放锁，不同规格可并行。冲突时等待释放。
中断后用 `spex lock status "$spec_path"` 查看锁。只有确认原代理和所有子代理均已停止，
才可用查到的 ID 为同一命令接管锁，执行
`spex lock takeover "$spec_path" --expected "$lock_id" --confirm-stopped`。
ID 变化时停止。妥善保管返回的 `owner`，通过 `SPEX_SPEC_SESSION` 私下传给后续助手。
确认子代理已停止、事务已结束或留下可恢复的证据后，执行
`spex lock release "$spec_path"`。不要手动删除锁。

**恢复执行。** 正常释放后可重新运行 `/spex apply`。持有执行锁时，
`spex apply-helper resume "$spec_name"` 会在开始新工作前核查进度。

1. 若已有 `implemented_at` 但 `commit_title` 为空，代理会核对任务、绑定工作树、Git 历史和差异。
   确认 HEAD 就是该任务的提交后，用完整 SHA 执行
   `spex apply-helper record-commit --name "$spec_name" --id "$id" --head "$sha"`
   补记标题，避免重复提交。
2. 尚未提交时，先核实变更再继续。归属不明时停止并保留现场。
   用 `spex apply-helper abandon "$spec_name"` 检查能否安全取消。
3. Spex 不记录钩子的执行状态。再次运行预检查或手动执行
   `spex apply-helper post-action --name "$spec_name"` 前，先核对外部结果。
   最后一步的完成时间在钩子运行前保存，钩子失败也会保留。

---

## 关于 spex 的开发

- **仓库地址**：[https://github.com/jiangxin/spex](https://github.com/jiangxin/spex)
- `SKILL.md` 是一个路由文件，逻辑拆解到 `commands/*.md` 中。
- 模板文件在 `templates/*.md` 下。
- 脚本在 `skills/spex/scripts/` 目录下，使用 Python 3.9+ 编写。
- 运行 `make` 查看可用目标，每次提交前运行 `make check`。
- Markdown lint 需要 Node.js 和 `npx`。首次使用时，`npx` 会将固定版本的检查工具下载到 npm 缓存。Python lint 和测试只需要 Python。
- 测试、覆盖率、Python lint 和格式化目标会自动初始化 `.venv`，安装 `skills/spex/[dev]` 并使用其中的 Python，无需手动激活。
- 首次创建 `.venv` 时可用 `make dev-env PYTHON=python3.13` 选择解释器；切换解释器前删除 `.venv`。`skills/spex/pyproject.toml` 变化后会重新安装依赖；删除 `.venv/.dev-ready` 可强制重新安装。
- 运行测试：`make test`（快速），`make test-all`（全部，包含慢测试）。
