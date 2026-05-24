"""Skills loader for agent capabilities."""

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

# Default builtin skills directory (relative to this file)
BUILTIN_SKILLS_DIR = Path(__file__).parent.parent / "skills"


class SkillsLoader:
    """
    Loader for agent skills.

    Skills are markdown files (SKILL.md) that teach the agent how to use
    specific tools or perform certain tasks.
    """

    def __init__(self, workspace: Path, builtin_skills_dir: Path | None = None):
        self.workspace = workspace
        self.workspace_skills = workspace / "skills"
        self.builtin_skills = builtin_skills_dir or BUILTIN_SKILLS_DIR
        # Per-skill caches: keyed by skill name.  Each entry stores the file
        # mtime so we only re-read SKILL.md when it actually changes.
        # Avoids the 9-skill × 3-read-each pattern in build_skills_summary().
        self._skill_cache: dict[str, dict[str, Any]] = {}
        # Cache for build_skills_summary() output, invalidated when any
        # skill file changes or skills are added/removed.
        self._summary_cache: str | None = None
        self._summary_skill_signature: tuple | None = None

    def _read_skill_cached(self, name: str) -> tuple[str | None, Path | None]:
        """Read a skill's SKILL.md, using mtime-based cache.

        Returns ``(content, path)``.  Re-reads only if the file mtime changed.
        """
        # Check workspace first, then builtin (matches load_skill priority).
        for path in (self.workspace_skills / name / "SKILL.md",
                     (self.builtin_skills / name / "SKILL.md") if self.builtin_skills else None):
            if path is None or not path.exists():
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            cached = self._skill_cache.get(name)
            if cached and cached.get("path") == path and cached.get("mtime") == mtime:
                return cached["content"], path
            content = path.read_text(encoding="utf-8")
            # Pre-compute frontmatter and wtbot metadata once.
            frontmatter = self._parse_frontmatter(content)
            wtbot_meta = self._parse_wtbot_metadata(frontmatter.get("metadata", "")) if frontmatter else {}
            self._skill_cache[name] = {
                "path": path,
                "mtime": mtime,
                "content": content,
                "frontmatter": frontmatter,
                "wtbot_meta": wtbot_meta,
            }
            return content, path
        # Skill no longer exists — drop stale cache.
        self._skill_cache.pop(name, None)
        return None, None

    @staticmethod
    def _parse_frontmatter(content: str) -> dict:
        """Extract simple key:value YAML frontmatter from a markdown file."""
        if not content.startswith("---"):
            return {}
        match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
        if not match:
            return {}
        metadata: dict[str, str] = {}
        for line in match.group(1).split("\n"):
            if ":" in line:
                key, value = line.split(":", 1)
                metadata[key.strip()] = value.strip().strip('"\'')
        return metadata

    def list_skills(self, filter_unavailable: bool = True) -> list[dict[str, str]]:
        """
        List all available skills.

        Args:
            filter_unavailable: If True, filter out skills with unmet requirements.

        Returns:
            List of skill info dicts with 'name', 'path', 'source'.
        """
        skills = []

        # Workspace skills (highest priority)
        if self.workspace_skills.exists():
            for skill_dir in self.workspace_skills.iterdir():
                if skill_dir.is_dir():
                    skill_file = skill_dir / "SKILL.md"
                    if skill_file.exists():
                        skills.append({"name": skill_dir.name, "path": str(skill_file), "source": "workspace"})

        # Built-in skills
        if self.builtin_skills and self.builtin_skills.exists():
            for skill_dir in self.builtin_skills.iterdir():
                if skill_dir.is_dir():
                    skill_file = skill_dir / "SKILL.md"
                    if skill_file.exists() and not any(s["name"] == skill_dir.name for s in skills):
                        skills.append({"name": skill_dir.name, "path": str(skill_file), "source": "builtin"})

        # Filter by requirements
        if filter_unavailable:
            return [s for s in skills if self._check_requirements(self._get_skill_meta(s["name"]))]
        return skills

    def load_skill(self, name: str) -> str | None:
        """
        Load a skill by name.

        Args:
            name: Skill name (directory name).

        Returns:
            Skill content or None if not found.
        """
        content, _ = self._read_skill_cached(name)
        return content

    def load_skills_for_context(self, skill_names: list[str]) -> str:
        """
        Load specific skills for inclusion in agent context.

        Args:
            skill_names: List of skill names to load.

        Returns:
            Formatted skills content.
        """
        parts = []
        for name in skill_names:
            content = self.load_skill(name)
            if content:
                content = self._strip_frontmatter(content)
                parts.append(f"### Skill: {name}\n\n{content}")

        return "\n\n---\n\n".join(parts) if parts else ""

    def _skills_signature(self, all_skills: list[dict[str, str]]) -> tuple:
        """Build a cache key from skill names + their file mtimes."""
        sig: list[tuple[str, float]] = []
        for s in all_skills:
            cached = self._skill_cache.get(s["name"])
            mtime = cached["mtime"] if cached else 0.0
            sig.append((s["name"], mtime))
        return tuple(sig)

    def build_skills_summary(self) -> str:
        """
        Build a summary of all skills (name, description, path, availability).

        This is used for progressive loading - the agent can read the full
        skill content using read_file when needed.  Result is cached and
        only rebuilt when a SKILL.md file changes.

        Returns:
            XML-formatted skills summary.
        """
        all_skills = self.list_skills(filter_unavailable=False)
        if not all_skills:
            self._summary_cache = ""
            self._summary_skill_signature = ()
            return ""

        # Pre-warm cache for all skills so signature has accurate mtimes.
        for s in all_skills:
            self._read_skill_cached(s["name"])
        signature = self._skills_signature(all_skills)
        if self._summary_cache is not None and self._summary_skill_signature == signature:
            return self._summary_cache

        def escape_xml(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        lines = ["<skills>"]
        for s in all_skills:
            name = escape_xml(s["name"])
            path = s["path"]
            desc = escape_xml(self._get_skill_description(s["name"]))
            skill_meta = self._get_skill_meta(s["name"])
            available = self._check_requirements(skill_meta)

            lines.append(f"  <skill available=\"{str(available).lower()}\">")
            lines.append(f"    <name>{name}</name>")
            lines.append(f"    <description>{desc}</description>")
            lines.append(f"    <location>{path}</location>")

            # Show missing requirements for unavailable skills
            if not available:
                missing = self._get_missing_requirements(skill_meta)
                if missing:
                    lines.append(f"    <requires>{escape_xml(missing)}</requires>")

            lines.append("  </skill>")
        lines.append("</skills>")

        result = "\n".join(lines)
        self._summary_cache = result
        self._summary_skill_signature = signature
        return result

    def _get_missing_requirements(self, skill_meta: dict) -> str:
        """Get a description of missing requirements."""
        missing = []
        requires = skill_meta.get("requires", {})
        for b in requires.get("bins", []):
            if not shutil.which(b):
                missing.append(f"CLI: {b}")
        for env in requires.get("env", []):
            if not os.environ.get(env):
                missing.append(f"ENV: {env}")
        return ", ".join(missing)

    def _get_skill_description(self, name: str) -> str:
        """Get the description of a skill from its frontmatter."""
        meta = self.get_skill_metadata(name)
        if meta and meta.get("description"):
            return meta["description"]
        return name  # Fallback to skill name

    def _strip_frontmatter(self, content: str) -> str:
        """Remove YAML frontmatter from markdown content."""
        if content.startswith("---"):
            match = re.match(r"^---\n.*?\n---\n", content, re.DOTALL)
            if match:
                return content[match.end():].strip()
        return content

    def _parse_wtbot_metadata(self, raw: str) -> dict:
        """Parse skill metadata JSON from frontmatter (supports wtbot and openclaw keys)."""
        try:
            data = json.loads(raw)
            return data.get("wtbot", data.get("openclaw", {})) if isinstance(data, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def _check_requirements(self, skill_meta: dict) -> bool:
        """Check if skill requirements are met (bins, env vars)."""
        requires = skill_meta.get("requires", {})
        for b in requires.get("bins", []):
            if not shutil.which(b):
                return False
        for env in requires.get("env", []):
            if not os.environ.get(env):
                return False
        return True

    def _get_skill_meta(self, name: str) -> dict:
        """Get wtbot metadata for a skill (cached, no extra file reads)."""
        # Trigger cache fill if needed.
        self._read_skill_cached(name)
        cached = self._skill_cache.get(name)
        return cached.get("wtbot_meta", {}) if cached else {}

    def get_always_skills(self) -> list[str]:
        """Get skills marked as always=true that meet requirements."""
        result = []
        for s in self.list_skills(filter_unavailable=True):
            name = s["name"]
            wtbot_meta = self._get_skill_meta(name)
            if wtbot_meta.get("always"):
                result.append(name)
            elif (self.get_skill_metadata(name) or {}).get("always"):
                result.append(name)
        return result

    def get_skill_metadata(self, name: str) -> dict | None:
        """
        Get metadata from a skill's frontmatter (cached).

        Args:
            name: Skill name.

        Returns:
            Metadata dict or None.
        """
        # Trigger cache fill if needed.
        self._read_skill_cached(name)
        cached = self._skill_cache.get(name)
        if not cached:
            return None
        frontmatter = cached.get("frontmatter")
        return frontmatter or None
