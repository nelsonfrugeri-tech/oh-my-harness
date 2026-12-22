"""Instala oh-my-harness no estado global do Kiro CLI (~/.kiro).

Fonte de verdade: o repositório (core/) e o adapter Kiro (harness/kiro/). O estado instalado é
derivado e registrado em ~/.kiro/omh/manifest.json; o instalador só altera o que registrou ou
o que reconhece como instalação legada do próprio oh-my-harness, sempre com backup.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

MANIFEST_VERSION = 1
MODES = ("discoverer", "developer", "reviewer")
DEFAULT_AGENT = "harness"
# The Kiro payload wrapper belongs to the installer; portable hook logic stays in core/hooks/.
HOOK_WRAPPER = Path(__file__).resolve().parent / "kiro-hook.sh"
INTEGRATIONS = {
    "skills": {
        "evals-skills": {"url": "https://github.com/ai-evals-course/evals-skills.git", "dir": "skills"},
        "langchain-skills": {"url": "https://github.com/langchain-ai/langchain-skills.git", "dir": "skills"},
    },
    "mcp": {
        "langchain-docs": "https://docs.langchain.com/mcp",
        "langchain-reference": "https://reference.langchain.com/mcp",
    },
}


class InstallConflict(RuntimeError):
    pass


def setting_value(text: str) -> str:
    return re.sub(r"\s*\((global|workspace)\)$", "", text.strip()).strip('"')


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def significant(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


# ---------------------------------------------------------------- rendering


class Renderer:
    def __init__(self, source: Path, adapter: Path) -> None:
        self.manifest = json.loads((source / "core/agents/routing.json").read_text(encoding="utf-8"))
        self.spec = json.loads((adapter / "agents.spec.json").read_text(encoding="utf-8"))

    def roles(self) -> list[str]:
        roles = sorted(self.manifest["roles"])
        missing = set(roles) ^ set(self.spec["overlays"])
        if missing:
            raise InstallConflict(f"overlay Kiro ausente ou sobrando para: {sorted(missing)}")
        return roles

    def agent(self, role_id: str, resources: list[str]) -> str:
        role = self.manifest["roles"][role_id]
        overlay = self.spec["overlays"][role_id]
        prompt = self._body(role)
        if overlay.get("prompt_addendum"):
            prompt = prompt.rstrip("\n") + "\n\n" + overlay["prompt_addendum"] + "\n"
        agent: dict[str, object] = {
            "name": role_id,
            "description": role["description"] + overlay.get("description_suffix", ""),
            "prompt": prompt,
            "tools": overlay["tools"],
            **self.spec["defaults"],
        }
        if "permissions" in overlay:
            agent["permissions"] = overlay["permissions"]
        if "welcome_message" in overlay:
            agent["welcomeMessage"] = overlay["welcome_message"]
        if resources:
            agent["resources"] = resources
        return json.dumps(agent, indent=2, ensure_ascii=False) + "\n"

    # Same canonical body as the shared-markdown and codex-toml adapters.
    def _body(self, role: dict) -> str:
        skills = ", ".join(f"`{skill}`" for skill in role["local_skills"])
        sections = (
            f"# {role['title']}",
            role["summary"],
            f"Use the installed local skills {skills} when applicable.",
            role["implementation_guidance"],
            self._routes(role),
            self._bullets("## Operating contract", role["operating_contract"]),
            self._bullets("## Boundaries", role["boundaries"]),
        )
        return "\n\n".join(section for section in sections if section) + "\n"

    def _routes(self, role: dict) -> str:
        if not role["routes"]:
            return ""
        syntax = self.manifest["routing_syntax"]
        header = "| " + " | ".join(syntax["columns"]) + " |"
        divider = "| " + " | ".join("---" for _ in syntax["columns"]) + " |"
        rows = []
        for route in role["routes"]:
            cells = (
                f"`{route['id']}`",
                ", ".join(route["match"]["any_of"]),
                ", ".join(route["match"]["none_of"]) or "none",
                f"`{route['entry']}`",
                route["sequence"],
                route["degraded_behavior"],
            )
            rows.append("| " + " | ".join(cells) + " |")
        return "\n".join((syntax["start_marker"], syntax["heading"], "", syntax["availability_notice"], "",
                          header, divider, "\n".join(rows), syntax["end_marker"]))

    @staticmethod
    def _bullets(heading: str, values: list[str]) -> str:
        return heading + "\n\n" + "\n".join(f"- {value}" for value in values)


# ---------------------------------------------------------------- installer


class Installer:
    def __init__(self, source: Path, adapter: Path, home: Path, integrations: bool) -> None:
        self.source, self.adapter, self.home = source, adapter, home
        self.omh = home / "omh"
        self.manifest_path = self.omh / "manifest.json"
        self.integrations = integrations
        self.renderer = Renderer(source, adapter)
        self.backup: Path | None = None
        self.log: list[str] = []

    # ------------------------------------------------------------ desired state

    def desired(self) -> tuple[dict[Path, str], dict[Path, Path]]:
        files: dict[Path, str] = {}
        links: dict[Path, Path] = {
            self.omh / "source": self.source,
            self.omh / "hooks/kiro-hook.sh": HOOK_WRAPPER,
        }
        for role in self.renderer.roles():
            local = self.omh / "local" / f"{role}.md"
            resources = [f"file://{local}"] if local.is_file() else []
            files[self.home / "agents" / f"{role}.json"] = self.renderer.agent(role, resources)
        for agent in sorted((self.adapter / "agents").glob("*.json")):
            files[self.home / "agents" / agent.name] = agent.read_text(encoding="utf-8")
        files[self.home / "steering/oh-my-harness.md"] = (self.adapter / "steering/oh-my-harness.md").read_text(encoding="utf-8")
        hooks = (self.adapter / "hooks/oh-my-harness.json").read_text(encoding="utf-8")
        files[self.home / "hooks/oh-my-harness.json"] = hooks.replace("{{hooks_dir}}", str(self.omh / "hooks"))
        files[self.home / "settings/permissions.yaml"] = (self.adapter / "permissions.yaml").read_text(encoding="utf-8")
        skills = sorted(p.parent for p in (*self.source.glob("core/skills/*/SKILL.md"), *self.adapter.glob("skills/*/SKILL.md")))
        # Vendor skills already cloned stay linked; --skip-integrations only skips fetching them.
        for name, spec in INTEGRATIONS["skills"].items():
            skills += sorted(p.parent for p in (self.omh / "vendor" / name / spec["dir"]).glob("*/SKILL.md"))
        names: dict[str, Path] = {}
        for skill in skills:
            if skill.name in names:
                raise InstallConflict(f"nome de skill duplicado: {skill.name} ({names[skill.name]} e {skill})")
            names[skill.name] = skill
            links[self.home / "skills" / skill.name] = skill
        return files, links

    # ------------------------------------------------------------ manifest

    def load_manifest(self) -> dict:
        if not self.manifest_path.exists():
            return {"version": MANIFEST_VERSION, "files": {}, "links": {}}
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if data.get("version") != MANIFEST_VERSION:
            raise InstallConflict(f"manifesto inválido: {self.manifest_path}")
        return data

    # ------------------------------------------------------------ legacy adoption

    def legacy(self) -> dict[Path, str]:
        """Paths of the earlier manual oh-my-harness setup on Kiro, with the reason they are ours."""
        found: dict[Path, str] = {}
        steering = self.home / "steering/config-kiro.md"
        claude = self.source / "harness/claude/CLAUDE.md"
        if steering.is_file() and claude.is_file() and steering.read_bytes() == claude.read_bytes():
            found[steering] = "cópia idêntica de harness/claude/CLAUDE.md (substituída por steering/oh-my-harness.md)"
        hooks = self.home / "hooks/omh-knowledge-base.json"
        if hooks.is_file() and "oh-my-harness" in hooks.read_text(encoding="utf-8"):
            found[hooks] = "hooks omh legados (substituídos por hooks/oh-my-harness.json)"
        guard = self.omh / "hooks/kb-write-guard-kiro.sh"
        if guard.is_file() and not guard.is_symlink():
            found[guard] = "wrapper legado (substituído por kiro-hook.sh)"
        old_skills = self.omh / "skills"
        if old_skills.is_dir() and all(p.is_symlink() and str(p.readlink()).startswith(str(self.source / "core/skills"))
                                       for p in old_skills.iterdir()):
            found[old_skills] = "links legados de skills (substituídos por ~/.kiro/skills/<nome>)"
        kb = self.home / "agents/knowledge-base.json"
        if kb.is_file():
            data = json.loads(kb.read_text(encoding="utf-8"))
            if any("oh-my-harness" in str(r) for r in data.get("resources", [])):
                found[kb] = "agent knowledge-base legado (substituído pelo render nativo)"
                prompt = self.home / "agents/prompts/knowledge-base.md"
                if prompt.is_file():
                    found[prompt] = "prompt legado do knowledge-base (o binding da máquina vai para omh/local/)"
        perms = self.home / "settings/permissions.yaml"
        desired = significant((self.adapter / "permissions.yaml").read_text(encoding="utf-8"))
        if perms.is_file():
            current = significant(perms.read_text(encoding="utf-8"))
            if current != desired and current == desired[: len(current)]:
                found[perms] = "perfil by-pass do omh sem a regra de session modes"
        return found

    def move_to_backup(self, path: Path, reason: str) -> None:
        if self.backup is None:
            self.backup = self.omh / f"backup-{time.strftime('%Y%m%d-%H%M%S')}"
        target = self.backup / path.relative_to(self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
        self.log.append(f"adotado: {path} -> {target} ({reason})")

    # ------------------------------------------------------------ apply

    def install(self) -> list[str]:
        if self.integrations:
            self.install_vendor()
        files, links = self.desired()
        manifest = self.load_manifest()
        legacy = self.legacy()
        self.preflight(files, links, manifest, legacy)
        for path, reason in legacy.items():
            if path.exists() or path.is_symlink():
                self.move_to_backup(path, reason)
        prompts = self.home / "agents/prompts"
        if prompts.is_dir() and not any(prompts.iterdir()):
            prompts.rmdir()
        self.remove_stale(files, links, manifest)
        for path, content in files.items():
            if path.is_file() and path.read_text(encoding="utf-8") == content:
                continue
            if path.exists():
                self.move_to_backup(path, "substituído por versão gerenciada")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".omh-tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, path)
            self.log.append(f"escrito: {path}")
        for path, target in links.items():
            if path.is_symlink() and path.readlink() == target:
                continue
            if path.is_symlink():
                path.unlink()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)
            self.log.append(f"link: {path} -> {target}")
        os.chmod(HOOK_WRAPPER, 0o755)
        self.write_manifest(files, links)
        if self.integrations:
            self.install_mcp()
        self.set_default_agent()
        return self.log

    def preflight(self, files, links, manifest, legacy) -> None:
        for path, content in files.items():
            if path in legacy or not path.exists():
                continue
            if path.is_symlink() or not path.is_file():
                raise InstallConflict(f"recusando substituir path que não é arquivo: {path}")
            current = path.read_bytes()
            if current == content.encode("utf-8"):
                continue
            recorded = manifest["files"].get(str(path))
            if recorded is None:
                raise InstallConflict(f"recusando substituir arquivo sem dono: {path}")
            if recorded != sha(current):
                raise InstallConflict(f"recusando substituir arquivo gerenciado modificado: {path}")
        for path, target in links.items():
            if not (path.exists() or path.is_symlink()):
                continue
            if path.is_symlink() and (path.readlink() == target or str(path) in manifest["links"]):
                continue
            raise InstallConflict(f"recusando substituir path existente: {path}")

    def remove_stale(self, files, links, manifest) -> None:
        for raw, digest in manifest["files"].items():
            path = Path(raw)
            if path not in files and path.is_file():
                if sha(path.read_bytes()) != digest:
                    raise InstallConflict(f"recusando remover arquivo gerenciado modificado: {path}")
                self.move_to_backup(path, "não faz mais parte do adapter")
        for raw in manifest["links"]:
            path = Path(raw)
            if path not in links and path.is_symlink():
                path.unlink()
                self.log.append(f"link desatualizado removido: {path}")

    def write_manifest(self, files, links) -> None:
        data = {
            "version": MANIFEST_VERSION,
            "source": str(self.source),
            "adapter": str(self.adapter),
            "files": {str(p): sha(c.encode("utf-8")) for p, c in sorted(files.items())},
            "links": {str(p): str(t) for p, t in sorted(links.items())},
        }
        self.omh.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self.log.append(f"manifesto: {self.manifest_path}")

    # ------------------------------------------------------------ integrations

    def install_vendor(self) -> None:
        for name, spec in INTEGRATIONS["skills"].items():
            clone = self.omh / "vendor" / name
            if (clone / ".git").is_dir():
                subprocess.run(["git", "-C", str(clone), "pull", "--ff-only", "-q"], check=False)
                self.log.append(f"integração atualizada: {clone}")
            else:
                clone.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["git", "clone", "-q", "--depth", "1", spec["url"], str(clone)], check=True)
                self.log.append(f"integração clonada: {spec['url']} -> {clone}")

    def install_mcp(self) -> None:
        config = self.home / "settings/mcp.json"
        servers = json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {}) if config.is_file() else {}
        for name, url in INTEGRATIONS["mcp"].items():
            if name in servers:
                self.log.append(f"ok: MCP {name} já registrado")
                continue
            subprocess.run(["kiro-cli", "mcp", "add", "--name", name, "--url", url, "--scope", "global"],
                           check=True, capture_output=True, text=True)
            self.log.append(f"MCP registrado: {name} ({url})")

    def set_default_agent(self) -> None:
        current = subprocess.run(["kiro-cli", "settings", "chat.defaultAgent"], capture_output=True, text=True)
        value = setting_value(current.stdout)
        if value == DEFAULT_AGENT:
            self.log.append(f"ok: chat.defaultAgent = {DEFAULT_AGENT}")
        elif value and current.returncode == 0 and "not set" not in value.lower() and "no value" not in value.lower():
            self.log.append(f"aviso: chat.defaultAgent = {value}; mantido (o by-pass exige o agent {DEFAULT_AGENT})")
        else:
            # `kiro-cli agent set-default` rejects v3-format agents (and still exits 0), so the
            # documented setting is the only path; read it back instead of trusting the exit code.
            subprocess.run(["kiro-cli", "settings", "chat.defaultAgent", DEFAULT_AGENT], capture_output=True, text=True)
            check = subprocess.run(["kiro-cli", "settings", "chat.defaultAgent"], capture_output=True, text=True)
            if setting_value(check.stdout) != DEFAULT_AGENT:
                raise InstallConflict(f"não foi possível definir chat.defaultAgent = {DEFAULT_AGENT}")
            self.log.append(f"chat.defaultAgent definido: {DEFAULT_AGENT}")

    # ------------------------------------------------------------ check

    def validate(self) -> list[str]:
        files, links = self.desired()
        problems, results = [], []
        for path, content in files.items():
            ok = path.is_file() and not path.is_symlink() and path.read_text(encoding="utf-8") == content
            (results if ok else problems).append(f"{'ok' if ok else 'divergente'}: {path}")
        for path, target in links.items():
            ok = path.is_symlink() and path.readlink() == target and target.exists()
            (results if ok else problems).append(f"{'ok' if ok else 'link inválido'}: {path}")
        for agent in sorted(p for p in files if p.parent.name == "agents"):
            run = subprocess.run(["kiro-cli", "agent", "validate", "--path", str(agent)], capture_output=True, text=True)
            ok = run.returncode == 0 and "error" not in (run.stdout + run.stderr).lower()
            (results if ok else problems).append(f"{'válido' if ok else 'inválido'}: {agent} {run.stderr.strip()}")
        for tool in ("python3", "jq", "git"):
            ok = shutil.which(tool) is not None
            (results if ok else problems).append(f"{'ok' if ok else 'ausente'}: {tool}")
        default = subprocess.run(["kiro-cli", "settings", "chat.defaultAgent"], capture_output=True, text=True)
        ok = setting_value(default.stdout) == DEFAULT_AGENT
        (results if ok else problems).append(f"{'ok' if ok else 'divergente'}: chat.defaultAgent = {default.stdout.strip() or 'não definido'}")
        leftover = self.legacy()
        problems += [f"legado pendente: {p} ({r})" for p, r in leftover.items()]
        if not self.manifest_path.exists():
            problems.append(f"manifesto ausente: {self.manifest_path}")
        return results + problems if not problems else ["FALHA"] + problems


def main() -> int:
    script_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Instala oh-my-harness no estado global do Kiro CLI.")
    parser.add_argument("--check", action="store_true", help="Valida sem alterar arquivos.")
    parser.add_argument("--skip-integrations", action="store_true", help="Não instala skills e MCP externos.")
    parser.add_argument("--source", type=Path, default=script_root, help="Raiz do repositório oh-my-harness.")
    parser.add_argument("--adapter", type=Path, default=script_root / "harness/kiro", help="Diretório do adapter Kiro.")
    parser.add_argument("--kiro-home", type=Path, default=Path.home() / ".kiro")
    args = parser.parse_args()
    source = args.source.expanduser().resolve()
    if not (source / "core/agents/routing.json").is_file():
        print(f"erro: {source} não é a raiz do oh-my-harness (use --source)", file=sys.stderr)
        return 1
    installer = Installer(source, args.adapter.expanduser().resolve(), args.kiro_home.expanduser().resolve(),
                          not args.skip_integrations)
    try:
        lines = installer.validate() if args.check else installer.install()
    except (InstallConflict, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"erro: {error}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 1 if lines and lines[0] == "FALHA" else 0


if __name__ == "__main__":
    raise SystemExit(main())
