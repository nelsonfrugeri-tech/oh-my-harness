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
| Permissions | `~/.kiro/settings/permissions.yaml` by-pass profile, via `--install-permission-profile` | `harness/kiro/permissions.yaml` |
| Default agent | `chat.defaultAgent = harness` (removes `delete_file`) | installer |
| Tool providers | `harness/kiro/capabilities.json` | adapter contract |

## By-pass permission profile

The default install preserves the existing permission configuration. Pass
`--install-permission-profile` to explicitly install or check the profile below. The installer
refuses to replace an unowned or modified permission file. In the active global home it also
requires the `harness` default agent before replacing the policy and preserves an explicitly
selected different agent. When staging in an alternate home, configure the default agent
before activating that profile.

`capability: all` allows tool capabilities and excludes `sandbox_network`. Kiro's built-in
protected-path rules still apply. The profile's `ask` rules cover shell deletion and reading
secrets by tool or shell, with precedence deny > ask > allow in every scope. `delete_file` shares `fs_write`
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
run as subagents and inherit steering, MCP, and the parent's permissions (the most restrictive
policy wins). `evidence-reviewer` denies `fs_write`; its shell remains available for tests, so
read-only is enforced for file tools only.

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
