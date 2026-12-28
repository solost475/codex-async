# codex-async

[简体中文](README.md) · **English** · [User guide](docs/guide.en.md)　[![CI](https://github.com/Solost475/codex-async/actions/workflows/ci.yml/badge.svg)](https://github.com/Solost475/codex-async/actions/workflows/ci.yml)

**Run long jobs in the background and wake the original Codex conversation when they finish.**

Your machine waits for tests, builds, or training runs to finish, saving the tokens Codex would spend polling. Codex verifies each step, asks only when it needs your input, and gives one final summary.

![Testing and packaging demo. The checklist advances from 1/4 to 4/4 and keeps each step’s duration visible. After 47 tests pass, Codex reports the package location in the original conversation.](docs/images/progress.en.gif)

Codex Desktop clients with inline cards show total elapsed time and each step’s duration in one live checklist. You can also [follow progress in your terminal](docs/guide.en.md#track-progress).

## Installation

Requires Git, Python 3.10+, and a signed-in Codex CLI. **The easiest way to install is to paste this into Codex.**

```text
Please install https://github.com/Solost475/codex-async
Clone the repo and run python3 install.py --agent (python on Windows).
If prompted, show me the update choices in a picker. Recommend option 1.
Rerun with --update-mode 1, 2, or 3 as selected, then run codex-async doctor.
```

<details>
<summary>Manual installation · Windows, macOS, Linux</summary>

**Windows (PowerShell)**

```powershell
git clone https://github.com/Solost475/codex-async.git
cd codex-async
python install.py
```

**macOS / Linux (including Ubuntu)**

```bash
git clone https://github.com/Solost475/codex-async.git
cd codex-async
python3 install.py
```

[Install with uv or pip](docs/guide.en.md#install-with-uv-or-pip)

</details>

Install once for all your projects. By default, codex-async checks daily for stable releases and updates silently when idle. You can also choose a confirmation dialog or turn off automatic checks. [Update settings](docs/guide.en.md#update-settings)

## Quick start

Open a new Codex conversation in your project and try this request.

```text
Use $codex-async to run the project tests in the background. If they all pass,
build the package and tell me where to find it. If any fail, find the cause.
```

You can also ask Codex to [run jobs in parallel](docs/guide.en.md#parallel-jobs), [train a model](docs/guide.en.md#background-training-and-code-review), or [resume when you save a file](docs/guide.en.md#resume-after-a-user-action).

[Troubleshooting](docs/guide.en.md#troubleshooting) · [Uninstall](docs/guide.en.md#uninstall) · [MIT license](LICENSE)
