# Getting started

This guide takes you from installation to the first GitHub issue or local-task run.

## Prerequisites

Install or make available:

- Python 3.10 or newer
- Git
- [GitHub CLI](https://cli.github.com/) (`gh`)
- One supported provider: [Codex CLI](https://developers.openai.com/codex/cli/), [Gemini CLI](https://github.com/google-gemini/gemini-cli), [Claude Code](https://docs.anthropic.com/en/docs/claude-code/cli-usage), [GitHub Copilot CLI](https://docs.github.com/en/copilot/concepts/copilot-surfaces/copilot-cli), or OpenRouter API access.
- The tools required by the target repository's test commands

The target must be an existing GitHub repository with an `origin` remote and a resolvable default branch.

Authenticate GitHub operations and export the API credential for the provider
selected in `agent_config.json`:

```bash
gh auth login
export CODEX_API_KEY='your-key'
# export GEMINI_API_KEY='your-key'
# export ANTHROPIC_API_KEY='your-key'
# export COPILOT_GITHUB_TOKEN='your-token'
# export OPENROUTER_API_KEY='your-key'
```

Agentic uses API-key or provider-token authentication for every provider; it
does not use native CLI or OAuth login state. Never put credential values in
`agent_config.json`. For isolated mode, list the selected variable in
`sandbox.pass_env` as described in the [configuration guide](configuration.md).

## Install Agentic

The recommended installation method on Debian, Ubuntu, and WSL is `pipx`:

```bash
sudo apt update
sudo apt install -y pipx
pipx ensurepath
```

Restart the shell if necessary. To install a published GitHub release, choose
a version from the [releases page](https://github.com/toanle88/Agentic/releases)
and install its wheel. For example:

```bash
AGENTIC_VERSION=1.0.0
pipx install "https://github.com/toanle88/Agentic/releases/download/v${AGENTIC_VERSION}/agentic_runner-${AGENTIC_VERSION}-py3-none-any.whl"
```

To install the current default branch instead of a pinned release, use:

```bash
pipx install git+https://github.com/toanle88/Agentic.git
```

To update an existing release installation, change `AGENTIC_VERSION` to the
new release and run:

```bash
AGENTIC_VERSION=1.0.1
pipx install --force "https://github.com/toanle88/Agentic/releases/download/v${AGENTIC_VERSION}/agentic_runner-${AGENTIC_VERSION}-py3-none-any.whl"
agentic --version
```

To uninstall the release:

```bash
pipx uninstall agentic-runner
```

Check the installation:

```bash
agentic --version
agentic --help
```

For Agentic development, use an editable installation instead:

```bash
git clone https://github.com/toanle88/Agentic.git
cd Agentic
pipx install --editable .
```

## Configure a target repository

From the target repository root, let Agentic create the personal configuration:

```bash
agentic init
```

The command detects a conservative starter check and adds `agent_config.json` to Git's local `.git/info/exclude`, without changing the target repository's `.gitignore`. Because local excludes are not shared, run `agentic init` separately in each clone. The command never overwrites an existing config by default. Select a provider with `agentic init --provider gemini` (supported values are `codex`, `gemini`, `claude`, `copilot`, and `openrouter`). Review the generated file and replace the starter command with the target project's real checks. Use `agentic init --agents` if the repository also needs a starter `AGENTS.md`; existing files are preserved. Start with the [configuration guide](configuration.md).

For shared repository guidance, copy [`AGENTS.example.md`](https://github.com/toanle88/Agentic/blob/main/AGENTS.example.md) to the target repository as `AGENTS.md` and customize it. See the [agent instructions guide](agent-instructions.md).

## Check the environment

```bash
agentic doctor
```

Agentic stores worktrees, run logs, shell records, dashboards, and a bounded application diagnostic log in a user-level state directory. The diagnostic log is `diagnostics/agentic.log` in the project namespace; inspect it with a pager or a JSON-lines viewer when diagnosing a handled error or crash. It contains sanitized runtime and stack context, not issue text, repository contents, credentials, or provider output. If both WSL Git and Windows Git must access the worktree, choose a shared mounted path:

```bash
agentic --state-dir /path/to/shared-agentic-state --issue 119
```

## Start a run

The default command opens the interactive supervisor:

```bash
cd /path/to/target-repository
agentic
```

Start a background job from its prompt:

```text
agentic> /run 119
agentic> /ps
agentic> /logs 1 80
```

For a foreground run, use:

```bash
agentic --issue 119
```

GitHub issue mode is the default. For manually pasted requirements, set
`"task_source": "local"` in `agent_config.json`, then use `/run` in the
interactive shell. Paste the task and finish with `/done`; local tasks can
still be published as GitHub draft pull requests.

To use a target repository without changing directories:

```bash
agentic --repo /path/to/target-repository --issue 119
```

## What happens next

Agentic creates or reuses an issue worktree, gives the issue to the developer, runs the configured checks, stages the proposed patch, and invokes an independent read-only reviewer. If the review rejects the patch, the worktree and evidence remain available for the next run.

See [Workflow](workflow.md) for resume, retry, publication, and monitoring details.
