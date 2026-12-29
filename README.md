# codex-async

**简体中文** · [English](README.en.md) · [使用指南](docs/guide.md) · [正式版](https://github.com/solost475/codex-async/releases)　[![CI](https://github.com/solost475/codex-async/actions/workflows/ci.yml/badge.svg)](https://github.com/solost475/codex-async/actions/workflows/ci.yml)

**Codex 既能等命令跑完，也能等你保存文件。准备好后，原对话自动继续。**

跑测试、打包或训练模型时，codex-async 在本机等待进程退出。你也可以让它等一份手动导出的报表。文件保存后，Codex 回到原对话核对数据，不用你再发一句“好了”。

![测试和打包演示。进度从 1/4 更新到 4/4，每步用时保留在右侧。47 项测试通过后，Codex 在原对话给出安装包位置。](docs/images/progress.zh.gif)

在支持内嵌卡片的 Codex Desktop 中，同一张清单会显示总用时和每一步的耗时。也可以[在终端实时查看进度](docs/guide.md#查看进度)。

## 安装

需要 Git、Python 3.10+ 和已登录的 Codex CLI。运行时只使用 Python 标准库。跨回合唤醒需要本机 App Server 能接管对话。桌面端独占对话时，默认安装的 MCP 工具会在当前回合等待结果。[检查兼容性](docs/guide.md#后台任务)

**推荐直接把下面这段话发给 Codex。**

```text
请帮我安装 https://github.com/solost475/codex-async
克隆后运行 python3 install.py --agent（Windows 用 python）。
若需选择，请用选项弹窗让我选更新方式，推荐第 1 项。
按我的选择加 --update-mode 1、2 或 3 完成安装，再用 codex-async doctor 检查。
```

<details>
<summary>手动安装 · Windows、macOS、Linux</summary>

**Windows（PowerShell）**

```powershell
git clone https://github.com/solost475/codex-async.git
cd codex-async
python install.py
```

**macOS / Linux（含 Ubuntu）**

```bash
git clone https://github.com/solost475/codex-async.git
cd codex-async
python3 install.py
```

[使用 uv 或 pip 安装](docs/guide.md#使用-uv-或-pip-安装)

</details>

安装一次即可跨项目使用。默认每天检查稳定版，任务空闲时静默更新。也可选择弹窗确认或关闭自动检查。[更新设置](docs/guide.md#更新设置)

<details>
<summary>安装会改哪些文件？如何撤销？</summary>

安装器会安装本地 CLI 和技能，注册 MCP 进度卡片，并在用户级 Codex 指令文件中追加一段可移除的偏好。安装时可用 `--no-card` 跳过卡片和回合内等待工具、`--no-guidance` 跳过指令变更、`--update-mode 3` 关闭自动检查。任务日志和历史默认保存在 `$CODEX_HOME/codex-async`。在仓库中运行 `python3 install.py --uninstall` 即可卸载，Windows 用 `python`。默认保留历史。[安装选项](docs/guide.md#安装选项) · [卸载说明](docs/guide.md#卸载)

</details>

## 快速上手

在项目里新开一个 Codex 对话，试试这条请求。

```text
用 $codex-async 在后台跑项目测试。全部通过就打包，告诉我安装包在哪。
如果有测试失败，帮我定位原因。
```

### 等我保存表格

在一个空目录里打开 Codex，发送下面的请求。

> 用 $codex-async 等我把 report.csv 保存到当前目录。监听启动后提醒我保存。文件到了，找出重复订单号，按订单号只保留第一条，告诉我合计金额变了多少。不要修改文件。

看到提示后，在当前目录保存 `report.csv`，或将同名文件移入该目录。文件稳定后，Codex 会在原对话核对订单。

文件和进程监听支持 Windows、macOS 和 Linux。网页和窗口监听目前需要 Windows 桌面，浏览器支持 Chrome 和 Edge。操作完成只触发复核，需要你授权的步骤仍会暂停。[更多等待方式](docs/guide.md#等你完成操作后继续) · [并行任务](docs/guide.md#并行任务)

[常见问题](docs/guide.md#常见问题) · [卸载](docs/guide.md#卸载) · [MIT 许可证](LICENSE)


## 友情链接

[LINUX DO](https://linux.do/)
