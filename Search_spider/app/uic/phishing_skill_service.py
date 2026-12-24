"""Institution-owned and explicitly inherited Skill documents for phishing reviews."""
from __future__ import annotations

import hashlib
from typing import Any

from .institution_registry import InstitutionRegistry
from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError, UICService


class PhishingSkillService:
    def __init__(self, repository: SQLiteUICRepository, identity: UICService, registry: InstitutionRegistry) -> None:
        self.repository = repository
        self.identity = identity
        self.registry = registry

    def get(self, actor: dict[str, Any], institution_id: str) -> dict[str, Any]:
        if not actor.get("enabled"):
            raise UICError(status=403, code="PERMISSION_DENIED", message="当前账号不可查看 Skill")
        institution = self.registry.get(institution_id)
        own_id = f"dedicated:{institution_id}"
        dedicated = self.repository.fetch_one("SELECT * FROM uic_phishing_skills WHERE skill_id=?", (own_id,))
        inheritance = None
        if dedicated is None:
            inheritance = self.repository.fetch_one(
                "SELECT source_institution_id FROM uic_phishing_skill_inheritance WHERE institution_id=?", (institution_id,)
            )
            if inheritance:
                dedicated = self.repository.fetch_one(
                    "SELECT * FROM uic_phishing_skills WHERE skill_id=?",
                    (f"dedicated:{inheritance['source_institution_id']}",),
                )
        source_id = str(dedicated["owner_institution_id"]) if dedicated else None
        if inheritance:
            source_id = str(inheritance["source_institution_id"])
        affected = []
        if source_id:
            affected = self.repository.fetch_all(
                "SELECT institution_id,name FROM uic_institutions WHERE institution_id=? OR institution_id IN "
                "(SELECT institution_id FROM uic_phishing_skill_inheritance WHERE source_institution_id=?) ORDER BY name",
                (source_id, source_id),
            )
        return {
            "institution_id": institution_id,
            "institution_name": institution["name"],
            "can_edit": self.identity.has_permission(actor, "service.phishing_website.write"),
            "dedicated": {
                **self._present(dedicated, source_id=source_id, inherited=bool(inheritance)),
                "source_institution_name": self.registry.get(source_id)["name"] if source_id else None,
                "affected_institutions": affected,
            },
        }

    @staticmethod
    def _present(row: dict[str, Any] | None, *, source_id: str | None, inherited: bool) -> dict[str, Any]:
        if row is None:
            return {"present": False, "filename": "机构专属Skill.md", "content_md": "", "version": 0,
                    "source_institution_id": source_id, "inherited": inherited}
        return {"present": True, "filename": row["filename"], "content_md": row["content_md"], "version": int(row["version"]),
                "sha256": row["sha256"], "updated_at": row["updated_at"], "source_institution_id": source_id, "inherited": inherited}

    def save(self, actor: dict[str, Any], institution_id: str, kind: str, filename: str, content_md: str, expected_version: int) -> dict[str, Any]:
        self.identity.require_permission(actor, "service.phishing_website.write")
        if kind != "dedicated":
            raise UICError(status=400, code="INVALID_SKILL_KIND", message="仅支持保存机构专属 Skill")
        filename = str(filename or "").strip()
        content_md = str(content_md or "")
        if not filename or len(filename) > 150 or "/" in filename or "\\" in filename or not filename.endswith(".md"):
            raise UICError(status=400, code="INVALID_SKILL_FILENAME", message="文件名必须是 .md 文件名")
        if not content_md.strip() or len(content_md.encode("utf-8")) > 512_000:
            raise UICError(status=400, code="INVALID_SKILL_CONTENT", message="Skill 内容不能为空且不能超过 500 KB")
        if type(expected_version) is not int or expected_version < 0:
            raise UICError(status=400, code="INVALID_EXPECTED_VERSION", message="版本号无效")
        now = utc_now_text()
        digest = hashlib.sha256(content_md.encode("utf-8")).hexdigest()
        with self.repository.transaction(immediate=True) as connection:
            # Ownership and inheritance compete even before a Skill row exists.
            self.registry.get(institution_id, for_update=True)
            owner_id = institution_id
            own = connection.execute("SELECT 1 FROM uic_phishing_skills WHERE skill_id=?", (f"dedicated:{institution_id}",)).fetchone()
            if own is None:
                inherited = connection.execute(
                    "SELECT source_institution_id FROM uic_phishing_skill_inheritance WHERE institution_id=?", (institution_id,)
                ).fetchone()
                if inherited:
                    owner_id = str(inherited["source_institution_id"])
            skill_id = f"dedicated:{owner_id}"
            old = connection.execute("SELECT version FROM uic_phishing_skills WHERE skill_id=?", (skill_id,)).fetchone()
            old_version = int(old["version"]) if old else 0
            if old_version != expected_version:
                raise UICError(status=409, code="SKILL_VERSION_CONFLICT", message="Skill 已被其他人修改，请刷新后重试")
            version = old_version + 1
            if old:
                changed = connection.execute(
                    "UPDATE uic_phishing_skills SET filename=?,content_md=?,sha256=?,version=?,updated_by=?,updated_at=? WHERE skill_id=? AND version=?",
                    (filename, content_md, digest, version, actor.get("user_id"), now, skill_id, old_version),
                ).rowcount
                if changed != 1:
                    raise UICError(status=409, code="SKILL_VERSION_CONFLICT", message="Skill 已被其他人修改，请刷新后重试")
            else:
                connection.execute(
                    "INSERT INTO uic_phishing_skills(skill_id,kind,owner_institution_id,filename,content_md,sha256,version,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?,?)",
                    (skill_id, kind, owner_id, filename, content_md, digest, actor.get("user_id"), now, now),
                )
            connection.execute(
                "INSERT INTO uic_phishing_skill_revisions(skill_id,revision,filename,content_md,sha256,edited_from_institution_id,actor_user_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (skill_id, version, filename, content_md, digest, institution_id, actor.get("user_id"), now),
            )
            self.repository.add_audit_in_transaction(
                connection, actor_user_id=actor.get("user_id"), action="phishing_skill.save", target_type="phishing_skill",
                target_id=skill_id, detail={"kind": kind, "version": version, "sha256": digest, "edited_from_institution_id": institution_id,
                                            "source_institution_id": owner_id},
            )
        return self.get(actor, institution_id)

    def set_inheritance(self, actor: dict[str, Any], institution_id: str, source_institution_id: str) -> dict[str, Any]:
        self.identity.require_permission(actor, "service.phishing_website.write")
        now = utc_now_text()
        with self.repository.transaction(immediate=True) as connection:
            child = self.registry.get(institution_id, for_update=True)
            self.registry.get(source_institution_id)
            if child["parent_institution_id"] != source_institution_id:
                raise UICError(status=400, code="INVALID_SKILL_SOURCE", message="只能继承直接上级机构的专属 Skill")
            if not self.repository.fetch_one("SELECT 1 FROM uic_phishing_skills WHERE skill_id=?", (f"dedicated:{source_institution_id}",)):
                raise UICError(status=400, code="SKILL_SOURCE_MISSING", message="上级机构没有专属 Skill")
            if self.repository.fetch_one("SELECT 1 FROM uic_phishing_skills WHERE skill_id=?", (f"dedicated:{institution_id}",)):
                raise UICError(status=409, code="SKILL_ALREADY_OWNED", message="当前机构已有专属 Skill")
            existing = connection.execute("SELECT source_institution_id FROM uic_phishing_skill_inheritance WHERE institution_id=?", (institution_id,)).fetchone()
            if existing and existing["source_institution_id"] != source_institution_id:
                raise UICError(status=409, code="SKILL_INHERITANCE_CONFLICT", message="当前机构已继承其他 Skill")
            if not existing:
                connection.execute("INSERT INTO uic_phishing_skill_inheritance(institution_id,source_institution_id,updated_by,created_at,updated_at) VALUES(?,?,?,?,?)",
                                   (institution_id, source_institution_id, actor.get("user_id"), now, now))
                self.repository.add_audit_in_transaction(connection, actor_user_id=actor.get("user_id"), action="phishing_skill.inherit",
                    target_type="institution", target_id=institution_id, detail={"source_institution_id": source_institution_id})
        return self.get(actor, institution_id)
