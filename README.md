# 止雷提速

Windows 本地 Codex 插件。安装与使用见 [插件说明](plugins/stop-thunder-thinking/README.md)。

在项目根目录运行 `python -B -m unittest discover -s tests -v` 可回放钩子事件。测试使用临时目录，不会修改个人 Codex 配置。运行 `python -B build.py` 会校验清单并在 dist 目录生成可解压安装的 ZIP。打包校验需要 PyYAML，插件运行和单元测试只用标准库。

插件以 `plugins/stop-thunder-thinking` 为唯一源码目录。安装器按固定清单向独立本地市场复制运行所需文件，通过当前电脑上的 Codex 命令行注册和安装。切勿在 Codex 缓存目录中修改代码。
