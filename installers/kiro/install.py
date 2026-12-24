"""Instala oh-my-harness no estado global do Kiro CLI (~/.kiro).

Fonte de verdade: o repositório (core/) e o adapter Kiro (harness/kiro/). O estado instalado é
derivado e registrado em ~/.kiro/omh/manifest.json. O instalador recusa substituir
arquivos ou links sem comprovação de ownership pelo manifesto.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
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


# ---------------------------------------------------------------- permission profile merge

TOP_LEVEL_KEY = re.compile(r"([A-Za-z_][\w-]*):(?:[ ]+(.*?))?[ ]*$")
EMPTY_VALUES = ("", "[]", "null", "~")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_content(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def yaml_sections(text: str) -> dict[str, tuple[str, list[str]]]:
    """Split a block-style YAML mapping into top-level key -> (inline value, block lines).

    Only the subset the merge can preserve is accepted: one document, top-level keys at column 0,
    spaces for indentation. Raises ValueError with the reason otherwise.
    """
    sections: dict[str, tuple[str, list[str]]] = {}
    current: list[str] | None = None
    seen_content = False
    for number, line in enumerate(text.splitlines(), start=1):
        if "\t" in line[: _indent(line) + 1] and line.strip():
            raise ValueError(f"linha {number}: use espaços, não tabulação, na indentação")
        if not _is_content(line):
            if current is not None:
                current.append(line)
            continue
        if line[0] == " " or line == "-" or line.startswith("- "):
            if current is None:
                raise ValueError(f"linha {number}: conteúdo fora de uma chave de topo")
            current.append(line)
            continue
        if line.rstrip() == "---" and not seen_content:
            seen_content = True
            continue
        seen_content = True
        match = TOP_LEVEL_KEY.fullmatch(line)
        if not match:
            raise ValueError(f"linha {number}: chave de topo não suportada: {line.strip()!r}")
        key, inline = match.group(1), re.sub(r"(^|\s+)#.*$", "", match.group(2) or "")
        if key in sections:
            raise ValueError(f"linha {number}: chave {key!r} repetida")
        current = []
        sections[key] = (inline, current)
    return sections


def reindent_sequence(lines: list[str], indent: int) -> tuple[list[str], int]:
    """Shift a block sequence so its items start at `indent`; returns the lines and item count."""
    content = [line for line in lines if _is_content(line)]
    if not content:
        return [], 0
    base = _indent(content[0])
    if not content[0].lstrip().startswith("-"):
        raise ValueError("`rules:` precisa ser uma lista em bloco (itens começando com `- `)")
    if any(_indent(line) < base for line in content):
        raise ValueError("indentação da lista `rules:` inconsistente")
    shift = indent - base
    shifted = []
    for line in lines:
        if not line.strip():
            shifted.append("")
        elif shift >= 0:
            shifted.append(" " * shift + line)
        else:
            shifted.append(line[min(-shift, _indent(line)):])
    while shifted and not shifted[-1]:
        shifted.pop()
    items = sum(1 for line in content if _indent(line) == base and line.lstrip().startswith("-"))
    return shifted, items


def merge_permissions(adapter: str, local: str, local_path: Path) -> tuple[str, int]:
    """Append the rules (and policies) of the machine-local profile to the adapter profile.

    Kiro applies deny > ask > allow regardless of order, so appended deny/ask rules keep their
    effect. Returns the generated profile and the number of local rules merged.
    """
    adapter_sections = yaml_sections(adapter)
    keys = list(adapter_sections)
    if not keys or keys[-1] != "rules" or adapter_sections["rules"][0]:
        raise InstallConflict("perfil do adapter precisa terminar com a lista `rules:` em bloco")
    local_sections = yaml_sections(local)
    extra = sorted(set(local_sections) - {"rules", "policies"})
    if extra:
        raise ValueError(f"chaves não suportadas: {', '.join(extra)} (aceitas: rules, policies)")
    rules, count = [], 0
    if "rules" in local_sections:
        inline, block = local_sections["rules"]
        if inline not in EMPTY_VALUES or (inline and any(_is_content(line) for line in block)):
            raise ValueError("`rules:` precisa ser uma lista em bloco, não um valor na mesma linha")
        rules, count = reindent_sequence(block, 2)
    policies = []
    if "policies" in local_sections:
        if "policies" in adapter_sections:
            raise InstallConflict("o perfil do adapter já define `policies:`; remova-o do arquivo local")
        inline, block = local_sections["policies"]
        policies = [f"policies: {inline}".rstrip(), *block]
        while policies and not policies[-1].strip():
            policies.pop()
    if not count and not policies:
        return adapter, 0
    merged = adapter.rstrip("\n") + "\n"
    if rules:
        merged += f"\n  # Regras locais anexadas pelo instalador: {local_path}\n" + "\n".join(rules) + "\n"
    if policies:
        merged += f"\n# Policies locais anexadas pelo instalador: {local_path}\n" + "\n".join(policies) + "\n"
    return merged, count


def setting_value(text: str) -> str:
    return re.sub(r"\s*\((global|workspace)\)$", "", text.strip()).strip('"')


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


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
    def __init__(self, source: Path, adapter: Path, home: Path, integrations: bool,
                 install_permission_profile: bool = True) -> None:
        self.source, self.adapter, self.home = source, adapter, home
        self.omh = home / "omh"
        self.manifest_path = self.omh / "manifest.json"
        self.integrations = integrations
        self.install_permission_profile = install_permission_profile
        self.permission_profile = self.home / "settings/permissions.yaml"
        self.local_permissions = self.omh / "local/permissions.yaml"
        # Set by plan_permission_profile when an unowned or modified profile must move to omh/local.
        self.permission_migration: str | None = None
        self.pending_local_permissions: str | None = None
        self.merged_local_rules = 0
        self.previous_default_agent: str | None = None
        self.global_scope = home == (Path.home() / ".kiro").resolve()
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
        hooks = json.loads((self.adapter / "hooks/oh-my-harness.json").read_text(encoding="utf-8"))
        wrapper = shlex.quote(str(self.omh / "hooks/kiro-hook.sh"))
        for hook in hooks["hooks"]:
            action = hook["action"]
            action["command"] = action["command"].replace("{{hooks_dir}}/kiro-hook.sh", wrapper)
        files[self.home / "hooks/oh-my-harness.json"] = json.dumps(hooks, indent=2, ensure_ascii=False) + "\n"
        if self.install_permission_profile:
            files[self.permission_profile] = self.permission_content()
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

    def permission_content(self) -> str:
        adapter = (self.adapter / "permissions.yaml").read_text(encoding="utf-8")
        local = self.pending_local_permissions
        origin = self.local_permissions
        if local is None:
            self.require_local_path(origin)
            if not origin.exists():
                return adapter
            if not origin.is_file():
                raise InstallConflict(f"recusando perfil local que não é arquivo: {origin}")
            try:
                local = origin.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError as error:
                raise InstallConflict(f"perfil local não está em UTF-8: {origin}") from error
        try:
            content, self.merged_local_rules = merge_permissions(adapter, local, origin)
        except ValueError as error:
            source = self.permission_profile if self.pending_local_permissions is not None else origin
            raise InstallConflict(
                f"não foi possível fundir {source} ao perfil do oh-my-harness: {error}. Deixe nesse arquivo "
                "só `rules:` com uma lista em bloco (e, se quiser, `policies:`); o instalador o guarda em "
                f"{origin} e anexa as regras ao perfil. Ou rode com --skip-permission-profile para manter "
                "suas permissões sem o perfil") from error
        return content

    def plan_permission_profile(self, manifest: dict) -> None:
        """Decide, before any write, whether the current profile moves to backup and omh/local."""
        path = self.permission_profile
        self.require_local_path(path)
        if not self.install_permission_profile or path.is_symlink() or not path.is_file():
            return  # absent: nothing to keep; link or directory: preflight refuses it
        current = path.read_bytes()
        if current == self.permission_content().encode("utf-8"):
            return
        digest = manifest["files"].get(str(path))
        if digest == sha(current):
            return
        self.permission_migration = "sem dono" if digest is None else "gerenciado e modificado"
        if not self.local_permissions.exists():
            try:
                self.pending_local_permissions = current.decode("utf-8-sig")
            except UnicodeDecodeError as error:
                raise InstallConflict(f"recusando migrar {path}: o arquivo não está em UTF-8") from error
            self.permission_content()

    def install_permission_file(self, content: str) -> None:
        path = self.permission_profile
        if self.permission_migration:
            self.move_to_backup(path, f"perfil {self.permission_migration}; regras preservadas em {self.local_permissions}")
            if self.pending_local_permissions is not None:
                write_atomic(self.local_permissions, self.pending_local_permissions)
                self.log.append(f"local criado: {self.local_permissions} (cópia de {path}; revise regras "
                                "repetidas do perfil do adapter)")
            else:
                self.log.append(f"local mantido: {self.local_permissions}; o arquivo anterior ficou só no backup")
        self.install_file(path, content)
        if self.merged_local_rules:
            self.log.append(f"regras fundidas: {self.merged_local_rules} regra(s) de {self.local_permissions} "
                            f"anexadas a {path}")

    # ------------------------------------------------------------ manifest

    def load_manifest(self) -> dict:
        self.require_local_path(self.manifest_path)
        if self.manifest_path.is_symlink():
            raise InstallConflict(f"recusando manifesto por link: {self.manifest_path}")
        if not self.manifest_path.exists():
            return {"version": MANIFEST_VERSION, "files": {}, "links": {}}
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        previous = data.get("previous_default_agent")
        if data.get("version") != MANIFEST_VERSION or not isinstance(previous, (str, type(None))):
            raise InstallConflict(f"manifesto inválido: {self.manifest_path}")
        return data

    def move_to_backup(self, path: Path, reason: str) -> None:
        if self.backup is None:
            self.omh.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.backup = Path(tempfile.mkdtemp(prefix=f"backup-{stamp}-", dir=self.omh))
        target = self.backup / path.relative_to(self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
        self.log.append(f"backup: {path} -> {target} ({reason})")

    # ------------------------------------------------------------ apply

    def install(self) -> list[str]:
        self.require_matching_global_home()
        manifest = self.load_manifest()
        self.previous_default_agent = manifest.get("previous_default_agent")
        retained_files = {}
        if not self.install_permission_profile:
            path = str(self.permission_profile)
            if path in manifest["files"]:
                retained_files[path] = manifest["files"].pop(path)
        self.plan_permission_profile(manifest)
        files, links = self.desired()
        self.preflight(files, links, manifest)
        if self.global_scope and self.install_permission_profile:
            # Fail before any write when the CLI cannot report the current default agent.
            self.configured_default_agent(require_known=True)
        if self.integrations:
            for name in INTEGRATIONS["skills"]:
                git_dir = self.omh / "vendor" / name / ".git"
                self.require_local_path(git_dir)
                if git_dir.is_symlink():
                    raise InstallConflict(f"recusando configuração Git por link: {git_dir}")
            self.install_vendor()
            files, links = self.desired()
            self.preflight(files, links, manifest)
        self.remove_stale(files, links, manifest)
        for path, content in files.items():
            if path != self.permission_profile:
                self.install_file(path, content)
        for path, target in links.items():
            if path.is_symlink() and path.readlink() == target:
                continue
            if path.is_symlink():
                path.unlink()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)
            self.log.append(f"link: {path} -> {target}")
        if self.install_permission_profile:
            if self.global_scope:
                self.set_default_agent(require_harness=True)
            self.install_permission_file(files[self.permission_profile])
        self.write_manifest(files, links, retained_files)
        if self.global_scope:
            if self.integrations:
                self.install_mcp()
            if not self.install_permission_profile:
                self.set_default_agent()
        else:
            self.log.append("home alternativo: MCP global e chat.defaultAgent preservados")
        return self.log

    def install_file(self, path: Path, content: str) -> None:
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return
        if path.exists():
            self.move_to_backup(path, "substituído por versão gerenciada")
        write_atomic(path, content)
        self.log.append(f"escrito: {path}")

    def require_matching_global_home(self) -> None:
        override = os.environ.get("KIRO_HOME")
        if self.global_scope and override and Path(override).expanduser().resolve() != self.home:
            raise InstallConflict("KIRO_HOME aponta para outro perfil; use --kiro-home para prepará-lo")

    def require_local_path(self, path: Path) -> None:
        if not path.is_relative_to(self.home) or not path.parent.resolve().is_relative_to(self.home):
            raise InstallConflict(f"recusando path fora do diretório Kiro: {path}")

    def preflight(self, files, links, manifest) -> None:
        if not HOOK_WRAPPER.is_file() or not os.access(HOOK_WRAPPER, os.X_OK):
            raise InstallConflict(f"wrapper Kiro sem permissão de execução: {HOOK_WRAPPER}")
        managed_files = {Path(path): digest for path, digest in manifest["files"].items()}
        managed_links = {Path(path): target for path, target in manifest["links"].items()}
        for path in set(files) | set(links) | set(managed_files) | set(managed_links):
            self.require_local_path(path)
        for path in set(files) | set(managed_files):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise InstallConflict(f"recusando substituir path que não é arquivo: {path}")
            if not path.exists():
                continue
            current = path.read_bytes()
            if path in files and current == files[path].encode("utf-8"):
                continue
            if path == self.permission_profile and self.permission_migration:
                continue  # moved to backup and omh/local by install_permission_file
            if path not in managed_files:
                raise InstallConflict(f"recusando substituir arquivo sem dono: {path}")
            if managed_files[path] != sha(current):
                raise InstallConflict(f"recusando substituir arquivo gerenciado modificado: {path}")
        for path in set(links) | set(managed_links):
            if not (path.exists() or path.is_symlink()):
                continue
            if path.is_symlink():
                target = path.readlink()
                if target == links.get(path) or str(target) == managed_links.get(path):
                    continue
            raise InstallConflict(f"recusando substituir link sem dono ou modificado: {path}")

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

    def write_manifest(self, files, links, retained_files) -> None:
        file_hashes = {**retained_files, **{str(p): sha(c.encode("utf-8")) for p, c in files.items()}}
        data = {
            "version": MANIFEST_VERSION,
            "source": str(self.source),
            "adapter": str(self.adapter),
            "files": dict(sorted(file_hashes.items())),
            "links": {str(p): str(t) for p, t in sorted(links.items())},
        }
        if self.previous_default_agent:
            data["previous_default_agent"] = self.previous_default_agent
        write_atomic(self.manifest_path, json.dumps(data, indent=2) + "\n")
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

    def configured_default_agent(self, require_known: bool = False) -> str | None:
        current = subprocess.run(["kiro-cli", "settings", "chat.defaultAgent"], capture_output=True, text=True)
        value = setting_value(current.stdout)
        if current.returncode == 0 and value and "not set" not in value.lower() and "no value" not in value.lower():
            return value
        if require_known and current.returncode != 0:
            if "no value associated with chat.defaultagent" not in current.stderr.lower():
                raise InstallConflict("não foi possível consultar chat.defaultAgent; perfil de permissões preservado")
        return None

    def set_default_agent(self, require_harness: bool = False) -> None:
        """Select the harness agent; the permission profile replaces any other default.

        harness excludes delete_file, so deletion falls to the shell ask rule. Without the
        profile (require_harness=False) a user-selected agent is kept.
        """
        value = self.configured_default_agent(require_known=require_harness)
        if value == DEFAULT_AGENT:
            self.log.append(f"ok: chat.defaultAgent = {DEFAULT_AGENT}")
            return
        if value and not require_harness:
            self.log.append(f"aviso: chat.defaultAgent = {value}; mantido (o by-pass exige o agent {DEFAULT_AGENT})")
            return
        # `kiro-cli agent set-default` rejects v3-format agents (and still exits 0), so the
        # documented setting is the only path; read it back instead of trusting the exit code.
        subprocess.run(["kiro-cli", "settings", "chat.defaultAgent", DEFAULT_AGENT], capture_output=True, text=True)
        if self.configured_default_agent(require_known=require_harness) != DEFAULT_AGENT:
            previous = f" (valor anterior: {value})" if value else ""
            raise InstallConflict(f"não foi possível definir chat.defaultAgent = {DEFAULT_AGENT}{previous}")
        if value:
            self.previous_default_agent = value
            self.log.append(f"aviso: chat.defaultAgent era {value}; definido {DEFAULT_AGENT} porque o perfil de "
                            f"permissões exige um agent sem delete_file. Valor anterior salvo em "
                            f"{self.manifest_path} (previous_default_agent); use --skip-permission-profile "
                            f"para manter {value}")
        else:
            self.log.append(f"chat.defaultAgent definido: {DEFAULT_AGENT}")

    # ------------------------------------------------------------ check

    def validate(self) -> list[str]:
        self.require_matching_global_home()
        files, links = self.desired()
        problems, results = [], []
        for path, content in files.items():
            ok = path.is_file() and not path.is_symlink() and path.read_text(encoding="utf-8") == content
            (results if ok else problems).append(f"{'ok' if ok else 'divergente'}: {path}")
        for path, target in links.items():
            ok = path.is_symlink() and path.readlink() == target and target.exists()
            (results if ok else problems).append(f"{'ok' if ok else 'link inválido'}: {path}")
        if self.global_scope:
            results_for_agents, problems_for_agents = self.validate_global_agents(files)
            results.extend(results_for_agents)
            problems.extend(problems_for_agents)
        else:
            results.append("home alternativo: validação nativa do Kiro não executada")
        for tool in ("python3", "jq", "git"):
            ok = shutil.which(tool) is not None
            (results if ok else problems).append(f"{'ok' if ok else 'ausente'}: {tool}")
        if not self.manifest_path.exists():
            problems.append(f"manifesto ausente: {self.manifest_path}")
        return results + problems if not problems else ["FALHA"] + problems

    def validate_global_agents(self, files) -> tuple[list[str], list[str]]:
        results, problems = [], []
        for agent in sorted(p for p in files if p.parent.name == "agents"):
            run = subprocess.run(["kiro-cli", "agent", "validate", "--path", str(agent)], capture_output=True, text=True)
            ok = run.returncode == 0 and "error" not in (run.stdout + run.stderr).lower()
            (results if ok else problems).append(f"{'válido' if ok else 'inválido'}: {agent} {run.stderr.strip()}")
        default = subprocess.run(["kiro-cli", "settings", "chat.defaultAgent"], capture_output=True, text=True)
        ok = setting_value(default.stdout) == DEFAULT_AGENT
        (results if ok else problems).append(f"{'ok' if ok else 'divergente'}: chat.defaultAgent = {default.stdout.strip() or 'não definido'}")
        return results, problems


def main() -> int:
    script_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Instala oh-my-harness no estado global do Kiro CLI.")
    parser.add_argument("--check", action="store_true", help="Valida sem alterar arquivos.")
    parser.add_argument("--skip-integrations", action="store_true", help="Não instala skills e MCP externos.")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--skip-permission-profile", action="store_true",
                         help="Não instala nem verifica ~/.kiro/settings/permissions.yaml. Sem ele, os "
                              "sub-agents do Kiro CLI V3 voltam a pedir aprovação para chamadas que a "
                              "política da sessão principal não cobre.")
    profile.add_argument("--install-permission-profile", action="store_true",
                         help="Obsoleto: sem efeito; o perfil já é instalado e verificado por padrão.")
    parser.add_argument("--source", type=Path, default=script_root, help="Raiz do repositório oh-my-harness.")
    parser.add_argument("--adapter", type=Path, default=script_root / "harness/kiro", help="Diretório do adapter Kiro.")
    parser.add_argument("--kiro-home", type=Path, default=Path.home() / ".kiro")
    args = parser.parse_args()
    if args.install_permission_profile:
        print("aviso: --install-permission-profile está obsoleto e não tem efeito; "
              "o perfil de permissões é instalado por padrão", file=sys.stderr)
    source = args.source.expanduser().resolve()
    if not (source / "core/agents/routing.json").is_file():
        print(f"erro: {source} não é a raiz do oh-my-harness (use --source)", file=sys.stderr)
        return 1
    installer = Installer(source, args.adapter.expanduser().resolve(), args.kiro_home.expanduser().resolve(),
                          not args.skip_integrations, not args.skip_permission_profile)
    try:
        lines = installer.validate() if args.check else installer.install()
    except (InstallConflict, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"erro: {error}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 1 if lines and lines[0] == "FALHA" else 0


if __name__ == "__main__":
    raise SystemExit(main())
