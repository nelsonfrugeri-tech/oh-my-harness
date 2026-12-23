---
name: kiro
description: "Install, synchronize, verify, or diagnose oh-my-harness in global Kiro CLI state (~/.kiro) while preserving user configuration and authorization boundaries."
---

# Kiro Integration

Repository content is source of truth; everything under `~/.kiro` that the installer writes is
derived and recorded in `~/.kiro/omh/manifest.json`. Run `installers/kiro/install.py` and
validate with `install.py --check`. Never overwrite unowned files: the installer stops with the
exact conflict. The installer uses the manifest to verify ownership and detect modified files or
links. Move conflicting files from a manual installation to a backup outside the managed paths
before reinstalling. The installer backs up replacements of managed files under
`~/.kiro/omh/backup-<timestamp>-*/`.

When `--kiro-home` points outside the default `~/.kiro`, installation writes the selected
directory and skips global Kiro CLI settings and MCP registration. With an alternate home,
`--check` verifies files, links, and local prerequisites. Run native Kiro validation in its
active global profile. With the default destination, a conflicting `KIRO_HOME` stops
installation and verification before the CLI can use a different profile.

## Native representation

| Surface | Kiro artifact | Source |
| --- | --- | --- |
| Global policy | `~/.kiro/steering/oh-my-harness.md` (always included; custom agents and subagents inherit it) | `harness/kiro/steering/` |
| Skills | `~/.kiro/skills/<name>` symlinks (global: default and custom agents see them; Kiro prints the `Skill directory`, which resolves `<skill-dir>`) | `core/skills/`, `harness/kiro/skills/` |
| Agents | `~/.kiro/agents/<role>.json`, rendered from `core/agents/routing.json` roles plus `harness/kiro/agents.spec.json` overlays | rendered by the installer |
| Machine overlays | `~/.kiro/omh/local/<role>.md`, added as a `file://` resource when present; never in the repository | machine-local |
| Hooks | `~/.kiro/hooks/oh-my-harness.json` calling `~/.kiro/omh/hooks/kiro-hook.sh <hook>` | `harness/kiro/hooks/` + `installers/kiro/kiro-hook.sh` + `core/hooks/` |
| Permissions | `~/.kiro/settings/permissions.yaml` by-pass profile, installed and checked by default; opt out with `--skip-permission-profile` | `harness/kiro/permissions.yaml` + `~/.kiro/omh/local/permissions.yaml` (machine-local rules, appended) |
| Default agent | `chat.defaultAgent = harness` (removes `delete_file`); a replaced value is recorded as `previous_default_agent` in `~/.kiro/omh/manifest.json` | installer |
| Tool providers | `harness/kiro/capabilities.json` | adapter contract |

## By-pass permission profile

The installer installs the profile below and `--check` verifies it by default. Pass
`--skip-permission-profile` to preserve the existing permission configuration; install and check
then ignore `permissions.yaml`, and sub-agents prompt for every call the parent session's policy
does not cover. `--install-permission-profile` is deprecated and has no effect.

The installed profile is the adapter profile followed by the rules of the machine-local file
`~/.kiro/omh/local/permissions.yaml`, when it exists. That file holds a top-level `rules:` block
list and, optionally, `policies:`; the installer appends its rules to the `rules` list and
copies `policies:`. Because Kiro applies deny > ask > allow in any order, local `deny` and `ask`
rules keep their effect over the profile's `allow`. The manifest records the hash of the
generated content, and `--check` compares the installed file with the adapter plus local result,
so editing the local file requires a new install.

When `settings/permissions.yaml` is unowned (absent from the manifest) or a managed copy you
edited, the installer does not refuse. It moves the file to `~/.kiro/omh/backup-*`, copies it to
`omh/local/permissions.yaml` if that file does not exist yet, and writes the merged profile. The
log names the backup, the created or kept local file, and the number of merged rules. A copied
managed profile repeats the adapter rules, so review the local file and keep only your own rules.
If a file has other top-level keys, flow-style `rules:`, tabs, or several documents, the
installer refuses and names the file to fix, or `--skip-permission-profile`.

In the active global home the profile requires `chat.defaultAgent = harness`, because `harness`
excludes `delete_file` and deletion then falls to the shell `ask` rule. A different value is
replaced by `harness`; the previous value is saved as `previous_default_agent` in
`~/.kiro/omh/manifest.json` and the log prints a warning. To restore it, run
`kiro-cli settings chat.defaultAgent <value>`, which leaves `delete_file` without a prompt. With
`--skip-permission-profile` the installer keeps a user-selected agent. When staging in an
alternate home, configure the default agent before activating that profile.

`capability: all` allows tool capabilities and excludes `sandbox_network`. Kiro's built-in
protected-path rules still apply. The profile asks about known shell and MCP deletion operations
and about reading or editing sensitive paths through file tools or recognizable shell commands.
The rules match paths and command text. They cannot identify sensitive content by themselves.
Shell patterns match the whole sub-command and `*` spans spaces and slashes, so each name needs a
path boundary (` .env`, `/.env`, `.key` at the end of an argument, `secrets/`): commands such as
`process.env`, `d.keys()`, or `grep secret_key src` do not ask.
The precedence is deny > ask > allow in every scope. `delete_file` shares `fs_write`
with edits, so every managed agent excludes it and deletion goes through `rm`, which asks. The
default agent must be `harness` (or another agent without `delete_file`): `kiro_default` still has
it. A `subagent` deny rule enforces that the session modes never run as subagents.

## Hooks

`kiro-hook.sh` maps Kiro payloads (`execute_bash`, `fs_write`, `fs_append`, `str_replace`,
`tool_input.path`) to the canonical contract of `core/hooks/` and maps a `deny` decision to exit
2 with the reason on stderr. It drops `allow`/`ask` so a hook never relaxes permissions.
SessionStart stdout is injected as context. Kiro has no hook trust prompt; hook files under
`~/.kiro/hooks/` are loaded on the next session.

## Session modes

Start a mode with `kiro-cli chat --agent discoverer|developer|reviewer`. Modes have every tool
(`*`) except `delete_file` and orchestrate specialists through `invoke_sub_agent`; specialists
run as subagents and inherit steering and MCP. In Kiro CLI V3, every sub-agent tool call is
checked against the parent session's policy (user and workspace `permissions.yaml`, the parent
agent's permissions, and approvals given earlier in the session) and against the sub-agent's own
permissions. The stricter result wins, and a call the parent session's policy does not cover
prompts even when the sub-agent allows it
([Sub-agent permissions](https://kiro.dev/docs/custom-agents/subagents/)). The global profile
is therefore installed by default so sub-agents follow the same rules as the main agent; no
managed agent carries its own `allow` rules. `evidence-reviewer` denies `fs_write`; its shell
remains available for tests, so read-only is enforced for file tools only.

## Integrations

Without `--skip-integrations`, the installer clones `evals-skills` and `langchain-skills` into
`~/.kiro/omh/vendor/`, links their skills, and registers the `langchain-docs` and
`langchain-reference` HTTP MCP servers in the global `mcp.json` (no auth). Registration proves
configuration only; report installed, configured, reachable, and healthy separately.
Deja and Graphify own their steering, skills, and MCP entries; preserve them.

## Knowledge base

The `knowledge-base` agent is delegated with the parent `session_id` and `cwd`; it records
`generated.harness: kiro` and reads the parent transcript at
`~/.kiro/sessions/<workspace-hash>/<session-id>/messages.jsonl`. Machine KB paths and
infrastructure belong in `~/.kiro/omh/local/knowledge-base.md`.
