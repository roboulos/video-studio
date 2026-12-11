"""
skills_ext.py: the Skills extension (io.modelcontextprotocol/skills, SEP-2640, ext-skills specification/beta/skills.mdx)
on the MCP Python SDK's extension interface (mcp.server.extension.Extension, SEP-2133).

The SDK ships no Skills extension, so this is the one hand-written binding here; its wire shapes are the spec's:
- every file of every skill directory is a resource at skill://<skill-name>/<path> (SKILL.md is text/markdown);
- skills/list returns Skill entries {uri, frontmatter (verbatim), resources: [{uri, digest "sha256:<hex>", size}]}
  with resultType "complete", ttlMs and cacheScope (CacheableResult);
- skills/get returns {skill} for the URI of a SKILL.md, else error -32602.
"""
from __future__ import annotations

import hashlib
import sys
import mimetypes
import os
from typing import Any, Dict, List

from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import PaginatedRequestParams, RequestParams

EXTENSION_ID = "io.modelcontextprotocol/skills"
TTL_MS = 300_000


class GetSkillParams(RequestParams):
    uri: str


def _frontmatter(text: str) -> Dict[str, Any]:
    """The YAML frontmatter of a SKILL.md, verbatim as JSON. Refuses a file without one (the spec requires it)."""
    import yaml
    if not text.startswith("---"):
        raise ValueError("SKILL.md must begin with YAML frontmatter")
    end = text.find("\n---", 3)
    if end < 0:
        raise ValueError("SKILL.md frontmatter is not closed")
    data = yaml.safe_load(text[3:end])
    if not isinstance(data, dict) or "name" not in data or "description" not in data:
        raise ValueError("SKILL.md frontmatter needs name and description")
    return data


class Skills(Extension):
    """Serve each skill directory under root as skill://<name>/... and answer skills/list and skills/get."""

    identifier = EXTENSION_ID

    def __init__(self, root: str) -> None:
        self._entries: List[Dict[str, Any]] = []
        self._files: List[tuple[str, str, bytes]] = []  # (uri, mime, bytes)
        # A skill that cannot be read is skipped with its reason, and the other skills and the tools still start:
        # one bad front matter once stopped the whole server. test_each_shipped_skill_loads keeps a bad one out of
        # a release.
        self.skipped: Dict[str, str] = {}
        for name in sorted(os.listdir(root)):
            folder = os.path.join(root, name)
            skill_md = os.path.join(folder, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue
            try:
                front = _frontmatter(open(skill_md, encoding="utf-8").read())
                if front["name"] != name:
                    raise ValueError(f"skill folder {name!r} must equal its frontmatter name {front['name']!r}")
            except Exception as exc:  # a YAML error or a ValueError above
                self.skipped[name] = str(exc)[:300]
                print(f"video-studio: skill {name!r} skipped: {self.skipped[name]}", file=sys.stderr)
                continue
            resources = []
            for dirpath, _dirs, files in os.walk(folder):
                for f in sorted(files):
                    if f.startswith("."):
                        continue
                    path = os.path.join(dirpath, f)
                    rel = os.path.relpath(path, folder).replace(os.sep, "/")
                    data = open(path, "rb").read()
                    uri = f"skill://{name}/{rel}"
                    mime = "text/markdown" if f.endswith(".md") else (mimetypes.guess_type(f)[0] or "text/plain")
                    self._files.append((uri, mime, data))
                    resources.append({"uri": uri, "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)})
            resources.sort(key=lambda r: (r["uri"] != f"skill://{name}/SKILL.md", r["uri"]))
            self._entries.append({"uri": f"skill://{name}/SKILL.md", "frontmatter": front, "resources": resources})

    def settings(self) -> Dict[str, Any]:
        return {}

    def resources(self) -> List[ResourceBinding]:
        out = []
        for uri, mime, data in self._files:
            entry = next((e for e in self._entries if e["uri"] == uri), None)
            out.append(ResourceBinding(resource=TextResource(
                uri=uri, name=entry["frontmatter"]["name"] if entry else uri.rsplit("/", 1)[-1],
                description=entry["frontmatter"]["description"] if entry else None,
                mime_type=mime, text=data.decode("utf-8"))))
        return out

    def methods(self) -> List[MethodBinding]:
        async def list_skills(ctx: Any, params: PaginatedRequestParams) -> Dict[str, Any]:
            return {"resultType": "complete", "skills": self._entries, "ttlMs": TTL_MS, "cacheScope": "public"}

        async def get_skill(ctx: Any, params: GetSkillParams) -> Dict[str, Any]:
            for e in self._entries:
                if e["uri"] == params.uri:
                    return {"resultType": "complete", "skill": e, "ttlMs": TTL_MS, "cacheScope": "public"}
            raise MCPError(code=-32602, message=f"{params.uri} is not a skill this server serves")

        return [MethodBinding("skills/list", PaginatedRequestParams, list_skills),
                MethodBinding("skills/get", GetSkillParams, get_skill)]
