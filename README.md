# 止雷提速 · Stop Thunder Thinking 3.0

用于 Windows 本地 Codex 的第三方模型工作流插件。它按任务难度调整探索预算，识别重复读取和相同失败，帮助模型更早做有意义的验证。

## 快速开始

需要支持插件市场和 Hooks 的 Codex，且 Windows 上的 `python` 命令可运行 Python 3.9 或更高版本。

1. 打开 Codex 的「插件」→「添加插件市场」，粘贴下面的仓库链接并确认。

   ```text
   https://github.com/weleove/stop-thunder-thinking
   ```

2. 在新市场中找到「止雷提速」，点击「安装」并确认已启用。
3. 在「设置 → Hooks」中审阅来源为 `stop-thunder-thinking@stop-thunder` 的钩子，确认信任后新建本地会话。若未显示，完全退出并重启 Codex。

市场安装使用完整模式，无需下载 ZIP 或运行安装脚本。若已通过脚本安装，请先停用旧版，避免钩子重复执行。

也可以用命令行完成前两步。

```powershell
codex plugin marketplace add https://github.com/weleove/stop-thunder-thinking
codex plugin add stop-thunder-thinking@stop-thunder
```

在新会话中试用以下任务。

> [快修][统计] 修复登录测试失败，从首个报错开始，先验证原失败用例，再检查相关回归。

[完整使用说明](plugins/stop-thunder-thinking/README.md) · [验证结果与复测方法](BENCHMARKS.md)

## v3.0 从报错到复测

例如提交「[统计] 修复 src/auth.py:42 的登录报错」，插件会检查项目内的文件和引用关系，给出附近声明的行号、受影响文件数和候选测试数。下一轮发「继续」，仍待复测的报错可以重新关联到当前源码。提示中不插入源码、日志原文或项目脚本。

| 新能力 | 何时生效 |
| --- | --- |
| 智能行为检测 | 识别连续空搜、反复查询、重复失败、改后同错、多次修改未检查，以及连续命中缓存或跳过测试。用 `[统计]` 查看。 |
| 自动上下文整合 | 编程任务提到文件、失败检查给出位置或短追问沿用报错时，组合项目提示、行号、引用范围和复测状态。 |
| 多语言依赖分析 | `impact` 和 `diagnose` 新增 Python、JS/TS、Go、Rust，保留 Java、Kotlin、C/C++。可一次传入多种语言的改动文件。 |
| 自适应策略 | 默认模式遇到停滞时提前提醒，取得有效进展后恢复。手动档位优先，提醒不会中止验证或切换模型。 |

## 运行诊断和连续对话

需要自动选择常驻或轻量模式时，可改用脚本安装。[下载源码 ZIP](https://github.com/weleove/stop-thunder-thinking/archive/refs/heads/master.zip) 并完整解压，打开 `plugins/stop-thunder-thinking`，双击 `Install-Auto.cmd`。它会实测 Python 启动时间和常驻往返时间，并在隔离的 Codex 中检查服务是否可用。主机拒绝访问时自动安装轻量版。安装后重启 Codex，审阅本地市场 `stop-thunder-local` 的 Hooks。

```powershell
python -I -S -B -X utf8 .\plugins\stop-thunder-thinking\thunder.py doctor
```

`doctor` 查看安装、启用、最近钩子事件、本地回放和隔离连接结果。只做本地回放可加 `--offline`。没有证据的状态保留为未知。

在同一会话和项目中，先发「[快修] 修复登录测试失败」，下一轮发「继续」可以沿用快修并保留待复测项。用「[深查] 还是报错」切换策略，用「[默认] 继续」恢复自动分级。统计标签按轮使用。

## v2.3 验证准确性与查询速度

- 对相同命令按执行目录和代理隔离。全跳过、缓存命中和没有实测证据的测试成功不会消除原失败。处理重复、逆序和结束后迟到的事件。
- `diagnose` 共享一次扫描，`find` 批量查询符号缓存。Java 测试类按每批八个拆分，Windows 路径统一目录大小写，Make 与 CMake 的同名目标分开处理。

## 从错误定位到复测

在项目根目录把 `$tool` 指向解压出的 `thunder.py`。以下命令只给出建议，不执行项目构建。

```powershell
$tool = "D:\tools\stop-thunder-thinking\thunder.py"
python -I -S -B -X utf8 $tool diagnose build.log
python -I -S -B -X utf8 $tool impact src/auth.py web/src/login.ts
python -I -S -B -X utf8 $tool impact src/sum.cpp include/sum.hpp --build-dir out
python -I -S -B -X utf8 $tool context src/sum.cpp 42 --delta
```

- `diagnose` 从日志定位项目内源码，合并报错节选、定义、影响范围和测试建议。重复查看同一段代码可用 `context --delta`。
- `impact` 支持批量分析、依赖缓存和跨模块回归建议。C++ 可复用已有 CMake File API 回复、编译数据库和依赖文件。
- 默认模式按失败数和重复探索调整提醒时机。已知缺少的工具有短期提醒。全跳过、命中 Gradle 缓存和仍需复测的失败单独显示。
- `[统计]` 增加阶段、首次线索和补丁、首次检查与实测通过时间、重复查询比例、待复测数和部分钩子处理耗时。真实验收和 Token 差异由配对实验统计。

## 按工程选择验证范围

提交编程任务时会收到适用于当前构建工具和测试框架的建议。可直接提问「修复这个编译错误，先找出受影响的模块或目标，再跑相关测试」。原有快修、深查和统计标签仍可使用。

| 项目 | 可识别的工具 | 按文件分析的内容 |
| --- | --- | --- |
| Python | pytest、unittest | 本地导入、相对导入、包入口、受影响测试文件 |
| JavaScript / TypeScript | Jest、Vitest | 相对导入、再导出、require、目录入口和跨 JS/TS 引用 |
| Go | go.mod、go test | 同包源文件、模块内导入方和受影响包 |
| Rust | Cargo | mod、use、crate 和集成测试入口 |
| Java / Kotlin | Maven、Gradle、JUnit、TestNG | 包、导入、模块依赖、引用方、候选测试类 |
| C / C++ | CMake、Make、Ninja、MSBuild、CTest、GoogleTest | 头文件引用链、构建目标、链接关系和测试筛选条件 |

在目标项目根目录可用 `thunder.py profile` 查看识别结果，用 `thunder.py impact 相对文件路径` 查看影响范围和候选命令。分析只读本地文件，不执行构建脚本。静态匹配可能遗漏生成代码、动态配置或框架隐式依赖。修改公共接口后仍需验证调用方。

## 原有能力

| 功能 | 行为和边界 |
| --- | --- |
| 任务分级 | 微调、修复、开发和复杂任务使用不同检查时机，支持手动快修与深查。 |
| 循环检测 | 识别等价读取、双文件或三文件循环，以及反复搜索同一目标。不会拦截测试和写入。 |
| 上下文节选 | 按需提取报错行、相关声明、同文件调用点与日志首错。保留行号和原始数据。 |
| 项目索引 | 自动识别入口候选、目录与脚本名。按需建立符号索引，变化文件才重新解析。 |
| 失败记忆 | 关联项目、任务、代码版本及错误摘要，重复失败时建议换验证方法，过期或版本变化时不复用。 |
| 推理档位 | 桌面端给出策略建议。可选启动器在发请求前根据明确支持的档位选择 `--effort`。 |
| 运行开销 | 轻量版取消命令前同步等待。另提供实验性本地 MCP 进程。 |
| 进度判断 | 跟踪失败数变化、补丁后是否复查和最近一次检查状态。用户验收与回归结果独立评估。 |

## 开发与验证

运行时和单元测试仅依赖标准库。以下命令在仓库根目录运行。

```powershell
python -B -m unittest discover -s tests -v
python -B benchmark.py --impact
python -m pip install -r requirements-dev.txt
python -B benchmark.py --tokens
python -B build.py
```

构建脚本检查市场清单、两份插件清单、图标、钩子、技能元数据和压缩包内容。产物位于 `dist/stop-thunder-thinking-3.0.0.zip`。发布 GitHub 市场时，请将仓库根目录下的 `.agents/plugins/marketplace.json` 和完整的 `plugins/stop-thunder-thinking/` 一起提交到默认分支，包含隐藏的 `.codex-plugin/` 目录。市场直接读取仓库，无需上传构建产物。

安装器通过本机 Codex 注册独立的本地市场。插件不要求提供 API 密钥，不会自动更改当前模型或绕过审批。使用 `thunder.py run` 会调用用户原有的 Codex 配置，可能产生供应商费用。
