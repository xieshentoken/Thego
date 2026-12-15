# Thego 桌面版 · 2026-12-14

此分发包面向 macOS，含 Python 源码、Web 界面、求解器源码、测试和通用示例。请将整个文件夹解压到最终使用位置，不要覆盖已有安装。

## 首次运行

1. 安装 Python 3.12。首次安装需联网下载依赖。终端用户可以用环境变量 `THEGO_PYTHON` 指定解释器的绝对路径。
2. 双击 `setup.command` 创建独立虚拟环境并初始化 `Thego Data`。完成后，双击 `launch.command`。默认地址为 http://127.0.0.1:8766/ 。如果端口被占用，可在此文件夹下运行 `THEGO_PORT=18766 ./launch.command`。
3. 在 Projects 中选择「Thego 示例」，查看稳态和脉冲两个散热器模型。在 Runs 中打开稳态示例的 Problem 1 或 Problem 2。新项目请用 New project 创建。
4. 通过 `abort.command` 停止服务，或通过 `restart.command` 重启。已初始化的目录再次执行安装时会保留原来的数据关联。

服务仅监听本机。安装会生成带有本机路径的 `local_enhance/.command-state/data-root.json`。请在首次安装前确定存放位置。后续要迁移数据，请使用 Storage 中的迁移功能。备份时请同时保存数据目录和关联文件。请使用原始 ZIP 分发程序，避免转发安装后的目录。

## 数据范围

包内示例为通用散热器及其演示结果。未携带工作项目目录、私有 STEP、原始场文件、个人材料库、凭据、云端任务记录或回滚备份。程序内置 Learn 帮助保留原版 N001-RX 教学截图、算例摘要和教学数值。对外分享前请确认这些教学内容适合收件人。测试代码包含固定示例标识。

## 可选的外部工具

- Python 示例与界面可单独使用。共用网格 CHT 需要可用的 Docker 和指定 OpenFOAM v2512 镜像。启用 Docker 后可在本目录执行以下命令预取与当前源码匹配的镜像。求解时不会自动拉取镜像。

  ```sh
  cd local_enhance
  docker pull "$(.venv/bin/python -c 'from optimizer.cht.solver import IMAGE; print(IMAGE)')"
  ```

- 流场后处理请安装 ParaView，必要时通过 `THEGO_PVPYTHON` 指向 pvpython。热应力计算需要 CalculiX，可通过 `THEGO_CCX` 指定 ccx。
- 使用云计算请单独安装并登录 Google Colab CLI，准备对应云端计算环境。使用材料服务时请在本机配置连接。包内没有这些工具的账户信息。
- 详细配置、命令行计算和测试见 [技术说明](local_enhance/README.md)。压缩包内的 `SHA256SUMS` 用于安装前校验，解压后在本目录运行 `shasum -a 256 -c SHA256SUMS`。
