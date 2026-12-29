# codex-async

[简体中文](README.md) · **English** · [User guide](docs/guide.en.md) · [Releases](https://github.com/solost475/codex-async/releases)　[![CI](https://github.com/solost475/codex-async/actions/workflows/ci.yml/badge.svg)](https://github.com/solost475/codex-async/actions/workflows/ci.yml)

**Codex can wait for a command to finish or for you to save a file. Then the original conversation resumes.**

Your machine waits for tests, builds, or training runs to finish. If you need to export a report yourself, codex-async can watch for the file. Once you save it, Codex checks the data without a follow-up message from you.

![Testing and packaging demo. The checklist advances from 1/4 to 4/4 and keeps each step’s duration visible. After 47 tests pass, Codex reports the package location in the original conversation.](docs/images/progress.en.gif)

Codex Desktop clients with inline cards show total elapsed time and each step’s duration in one live checklist. You can also [follow progress in your terminal](docs/guide.en.md#track-progress).

## Installation

Requires Git, Python 3.10+, and a signed-in Codex CLI. The runtime uses only the Python standard library. Background wakeups require a local App Server that can resume the thread. When Desktop owns the thread, the bundled MCP tool waits in the current turn. [Check compatibility](docs/guide.en.md#background-jobs)

**The easiest way to install is to paste this into Codex.**

```text
Please install https://github.com/solost475/codex-async
Clone the repo and run python3 install.py --agent (python on Windows).
If prompted, show me the update choices in a picker. Recommend option 1.
Rerun with --update-mode 1, 2, or 3 as selected, then run codex-async doctor.
```

<details>
<summary>Manual installation · Windows, macOS, Linux</summary>

**Windows (PowerShell)**

```powershell
git clone https://github.com/solost475/codex-async.git
cd codex-async
python install.py
```

**macOS / Linux (including Ubuntu)**

```bash
git clone https://github.com/solost475/codex-async.git
cd codex-async
python3 install.py
```

[Install with uv or pip](docs/guide.en.md#install-with-uv-or-pip)

</details>

Install once for all your projects. By default, codex-async checks daily for stable releases and updates silently when idle. You can also choose a confirmation dialog or turn off automatic checks. [Update settings](docs/guide.en.md#update-settings)

<details>
<summary>What changes on my machine? How do I undo it?</summary>

The installer sets up a local CLI and skill, registers an MCP progress card, and appends a removable preference to your user-level Codex instructions. Pass `--no-card` to skip the card and in-turn waiting tool, `--no-guidance` to leave your instructions unchanged, or `--update-mode 3` to disable update checks. Logs and history default to `$CODEX_HOME/codex-async`. Run `python3 install.py --uninstall` from the checkout (use `python` on Windows). Uninstalling keeps history by default. [Installation options](docs/guide.en.md#installation-options) · [Uninstall](docs/guide.en.md#uninstall)

</details>

## Quick start

Open a new Codex conversation in your project and try this request.

```text
Use $codex-async to run the project tests in the background. If they all pass,
build the package and tell me where to find it. If any fail, find the cause.
```

### Wait for a file

Open an empty directory in Codex and send this request.

> Use $codex-async to wait for me to save report.csv here. Tell me when the watcher is ready. When the file arrives, find duplicate order IDs, keep the first row for each ID and report the change in the total. Leave the file unchanged.

When prompted, save `report.csv` in that directory or move it there. Once the file settles, Codex checks the orders in the original conversation.

File and process events work on Windows, macOS, and Linux. Browser and window events require a Windows desktop. Supported browsers are Chrome and Edge. An event prompts Codex to verify the result. Actions that require approval still pause for your decision. [Other ways to wait](docs/guide.en.md#resume-after-a-user-action) · [Parallel jobs](docs/guide.en.md#parallel-jobs)

[Troubleshooting](docs/guide.en.md#troubleshooting) · [Uninstall](docs/guide.en.md#uninstall) · [MIT license](LICENSE)
