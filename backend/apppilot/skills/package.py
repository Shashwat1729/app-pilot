"""Portable skill packages (`<id>.skill` = zip of the directory layout in docs/ARCHITECTURE.md).

Security stance: a package is *data*. We never execute anything from it. Importing yields a DRAFT
version plus an inspection report; installation requires explicit human approval. The integrity hash
detects corruption/tampering of a package in transit; it does NOT prove authorship. An optional Ed25519
signature (see signing.py) proves which key produced the manifest; trusting a key is a local decision.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any

import yaml

from apppilot.core.errors import IntegrityError, ValidationFailed
from apppilot.core.redaction import redact_deep
from apppilot.core.util import sha256_hex
from apppilot.skills import signing
from apppilot.skills.spec import SCHEMA_VERSION, Skill, SkillDocument
from apppilot.skills.validation import validate_skill

MAX_PACKAGE_BYTES = 5 * 1024 * 1024
MAX_FILES = 200
ALLOWED_TOP = {"manifest.yaml", "skill.yaml", "instructions.md", "metadata.json", "signature.json"}
ALLOWED_DIRS = {"tests/", "examples/"}
EXECUTABLE_EXT = {".exe", ".dll", ".so", ".dylib", ".sh", ".bat", ".cmd", ".ps1", ".py", ".js", ".mjs", ".jar", ".msi", ".com", ".vbs", ".scr", ".html", ".htm"}


@dataclass
class Inspection:
    skill_id: str
    version: str
    author: str
    license: str
    permissions: list[str]
    max_risk: str
    high_risk_steps: list[str]
    applications: list[str]
    domains_navigated: list[str]
    dependencies: list[str]
    integrity_ok: bool
    signed: bool = False
    signature_valid: bool = False
    signer_fingerprint: str | None = None
    signer_name: str = ""
    signer_trusted: bool = False
    validation_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _yaml(obj: Any) -> str:
    return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True)


def instructions_markdown(s: Skill) -> str:
    """Human-readable, DISPLAY-ONLY description generated from the structured spec."""
    lines = [f"# {s.name}", "", s.description, "", "## Inputs"]
    lines += [f"- `{i.name}` ({i.type}{', required' if i.required else ''}): {i.description}" for i in s.inputs] or ["- none"]
    lines += ["", "## Steps"]
    for n, st in enumerate(s.execution.steps, 1):
        lines.append(f"{n}. `{st.action.value}` {st.target.describe() if st.target else ''} {st.value or ''} — risk {st.risk.value}"
                     + (" **(irreversible)**" if st.irreversible else ""))
    lines += ["", "## Outputs"] + ([f"- `{o.name}`" for o in s.expected_outputs] or ["- none"])
    return "\n".join(lines) + "\n"


def demo_values(skill: Skill) -> list[tuple[str, str]]:
    """(input name, literal) pairs typed in the demonstration. Fixed options and values under 3 characters are left
    out: they are vocabulary ("Open", "Billing"), and replacing them would damage ordinary sentences."""
    free = {i.name for i in skill.inputs if i.type not in {"enum", "boolean"} and not i.enum}
    found = [(i.name, i.derived_from_demo) for i in skill.inputs if i.derived_from_demo]
    found += [(k, v) for t in skill.tests if t.origin == "demonstration" for k, v in t.inputs.items()]
    pairs = {(name, str(v).strip()) for name, v in found if name in free and v is not None and len(str(v).strip()) >= 3}
    return sorted(pairs, key=lambda p: (-len(p[1]), p))  # longest first, so a value inside another cannot split it


def _literal(value: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)


def scrub_demo_values(skill: Skill) -> Skill:
    """Copy of the skill without values captured from the demonstration (they can be real customer data):
    `derived_from_demo` evidence literals, the demonstration-origin test scenarios, and the same literals in
    descriptive text. Fields a run depends on (targets, step values, check parameters) are never rewritten;
    see `remaining_demo_values`."""
    values = [(name, _literal(v)) for name, v in demo_values(skill)]

    def clean(text: str) -> str:
        for name, pattern in values:
            text = pattern.sub(f"<{name}>", text)
        return text

    s = skill.model_copy(deep=True)
    for i in s.inputs:
        i.derived_from_demo = None
        i.description, i.aliases = clean(i.description), [clean(a) for a in i.aliases]
    s.tests = [t for t in s.tests if t.origin != "demonstration"]
    s.name, s.description = clean(s.name)[:120], clean(s.description)
    s.intent_phrases = [clean(p) for p in s.intent_phrases]
    for st in s.execution.steps:
        st.note = clean(st.note)
        if st.postcondition:
            st.postcondition.description = clean(st.postcondition.description)
    for o in s.expected_outputs:
        o.description = clean(o.description)
    for c in s.verification.checks:
        c.description = clean(c.description)
    for t in s.tests:
        t.description = clean(t.description)
    s.provenance.notes = clean(s.provenance.notes)
    return s


def remaining_demo_values(original: Skill, exported: Skill) -> list[str]:
    """Where a demonstration literal is still present after scrubbing (field paths only, never the values)."""
    values = [_literal(v) for _, v in demo_values(original)]
    found: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(node, list):
            for n, v in enumerate(node):
                walk(v, f"{path}[{n}]")
        elif node is not None and any(p.search(str(node)) for p in values):
            found.append(path)

    walk(exported.model_dump(mode="json"), "")
    return found


def export_package(skill: Skill, *, status: str = "ACTIVE", signing_key: Any = None, signer_name: str = "",
                   include_demo_values: bool = False) -> bytes:
    """Demonstration-derived values are removed unless `include_demo_values` is set explicitly."""
    left: list[str] = []
    if not include_demo_values:
        original, skill = skill, scrub_demo_values(skill)
        left = remaining_demo_values(original, skill)
    doc = SkillDocument(skill=skill).model_dump(mode="json", exclude_none=True)
    skill_yaml = _yaml(doc)
    files: dict[str, str] = {"skill.yaml": skill_yaml, "instructions.md": instructions_markdown(skill)}
    for t in skill.tests:
        files[f"tests/{t.id}.yaml"] = _yaml(t.model_dump(mode="json"))
    files["examples/inputs.yaml"] = _yaml({t.id: t.inputs for t in skill.tests})
    meta = {"exported_from_status": status, "provenance": skill.provenance.model_dump(mode="json")}
    if left:
        meta["demo_values_still_present_in"] = left
    files["metadata.json"] = json.dumps(redact_deep(meta), indent=2)
    manifest = {
        "package_format": 1, "schema_version": SCHEMA_VERSION, "id": skill.id, "name": skill.name, "version": skill.version,
        "author": skill.author, "license": skill.license, "permissions": skill.permissions,
        "dependencies": [d.model_dump() for d in skill.dependencies], "supported_applications": [a.id for a in skill.applications],
        "compatibility": skill.compatibility.model_dump(), "tests": [t.id for t in skill.tests],
        "files": {k: sha256_hex(v) for k, v in sorted(files.items())},
    }
    manifest["integrity"] = {"algorithm": "sha256", "package_hash": sha256_hex(json.dumps(manifest["files"], sort_keys=True))}
    files["manifest.yaml"] = _yaml(manifest)
    if signing_key is not None:
        files["signature.json"] = json.dumps(signing.sign(files["manifest.yaml"], signing_key, signer_name), indent=2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in sorted(files.items()):
            z.writestr(f"{skill.id}.skill/{name}", content)
    return buf.getvalue()


def _safe_read(data: bytes) -> dict[str, str]:
    if len(data) > MAX_PACKAGE_BYTES:
        raise ValidationFailed("package too large")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValidationFailed("not a valid .skill package (zip expected)") from e
    infos = [i for i in z.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        raise ValidationFailed("too many files in package")
    out: dict[str, str] = {}
    total = 0
    roots = {i.filename.split("/", 1)[0] for i in infos}
    if len(roots) != 1:
        raise ValidationFailed("package must contain a single top-level directory")
    root = roots.pop()
    for i in infos:
        name = i.filename
        if name.startswith("/") or ".." in name.split("/") or "\\" in name or re.match(r"^[a-zA-Z]:", name):
            raise ValidationFailed(f"unsafe path in package: {name!r}")
        rel = name[len(root) + 1:]
        if not rel:
            raise ValidationFailed("empty path in package")
        ext = "." + rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
        if ext in EXECUTABLE_EXT:
            raise ValidationFailed(f"executable/active content is not allowed in skill packages: {rel}")
        if rel not in ALLOWED_TOP and not any(rel.startswith(d) for d in ALLOWED_DIRS):
            raise ValidationFailed(f"unexpected file in package: {rel}")
        total += i.file_size
        if total > MAX_PACKAGE_BYTES * 3 or i.file_size > MAX_PACKAGE_BYTES:
            raise ValidationFailed("package expands too large")
        try:
            out[rel] = z.read(i).decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValidationFailed(f"non-text file in package: {rel}") from e
        except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError) as e:
            raise ValidationFailed(f"corrupted package entry {rel}: {e}") from e
    return out


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses anchors/aliases, so a hostile package cannot expand a 'billion laughs' document."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed in .skill packages")
        return super().compose_node(parent, index)


def _load_yaml(text: str | bytes) -> Any:
    return yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506 - safe loader subclass


def inspect_package(data: bytes, *, trusted_signers: set[str] | frozenset[str] = frozenset()) -> tuple[Skill, Inspection]:
    files = _safe_read(data)
    for req in ("manifest.yaml", "skill.yaml"):
        if req not in files:
            raise ValidationFailed(f"package missing {req}")
    try:
        manifest = _load_yaml(files["manifest.yaml"]) or {}
        raw = _load_yaml(files["skill.yaml"]) or {}
    except yaml.YAMLError as e:
        raise ValidationFailed(f"invalid YAML: {e}") from e
    if not isinstance(manifest, dict) or not isinstance(raw, dict) or not isinstance(manifest.get("files", {}), dict)             or not isinstance(manifest.get("integrity", {}), dict):
        raise ValidationFailed("manifest.yaml and skill.yaml must be mappings")
    declared = manifest.get("files", {})
    integrity_ok = True
    for name, h in declared.items():
        if name not in files or sha256_hex(files[name]) != h:
            integrity_ok = False
    for name in files:
        if name not in {"manifest.yaml", "signature.json"} and name not in declared:
            integrity_ok = False
    pkg_hash = sha256_hex(json.dumps(declared, sort_keys=True))
    if manifest.get("integrity", {}).get("package_hash") != pkg_hash:
        integrity_ok = False
    try:
        doc = SkillDocument.model_validate(raw)
    except Exception as e:  # noqa: BLE001 - pydantic errors become a user-facing validation failure
        raise ValidationFailed(f"skill.yaml does not match schema: {e}") from e
    skill = doc.skill
    skill.provenance.source = "import"
    skill.provenance.imported_from = f"{manifest.get('author', 'unknown')}/{manifest.get('id')}@{manifest.get('version')}"
    if manifest.get("id") != skill.id or manifest.get("version") != skill.version:
        integrity_ok = False
    rep = validate_skill(skill)
    nav = sorted({s.value for s in skill.execution.steps if s.action.value == "navigate" and s.value and s.value.startswith("http")})
    insp = Inspection(
        skill_id=skill.id, version=skill.version, author=skill.author, license=skill.license, permissions=skill.permissions,
        max_risk=skill.max_risk.value, high_risk_steps=[s.id for s in skill.execution.steps if s.risk.rank >= 2 or s.irreversible],
        applications=[a.id for a in skill.applications], domains_navigated=nav,
        dependencies=[d.skill_id for d in skill.dependencies], integrity_ok=integrity_ok,
        validation_errors=rep.errors, warnings=rep.warnings, files=sorted(files),
    )
    if "signature.json" in files:
        insp.signed = True
        try:
            sig = json.loads(files["signature.json"])
        except ValueError:
            sig = {}
        insp.signature_valid, insp.signer_fingerprint = signing.verify(files["manifest.yaml"], sig if isinstance(sig, dict) else {})
        insp.signer_name = str(sig.get("signer", ""))[:80] if isinstance(sig, dict) else ""
        insp.signer_trusted = bool(insp.signature_valid and insp.signer_fingerprint in trusted_signers)
        if not insp.signature_valid:
            insp.warnings.append("SIGNATURE INVALID: the package claims to be signed but the signature does not verify")
        elif not insp.signer_trusted:
            insp.warnings.append(f"Signed by an unknown key ({insp.signer_fingerprint}); a signature does not establish who the signer is")
    if not integrity_ok:
        insp.warnings.append("INTEGRITY CHECK FAILED: package contents do not match the manifest")
    return skill, insp


def require_integrity(insp: Inspection) -> None:
    if not insp.integrity_ok:
        raise IntegrityError("package integrity check failed", details=insp.to_dict())
    if insp.signed and not insp.signature_valid:
        raise IntegrityError("package signature is invalid", details=insp.to_dict())
