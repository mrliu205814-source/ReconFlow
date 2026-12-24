from __future__ import annotations

import uuid
import sqlite3
from typing import Any

from .repository import SQLiteUICRepository, utc_now_text
from .service import UICError


class InstitutionRegistry:
    def __init__(self, repository: SQLiteUICRepository) -> None:
        self.repository = repository

    def ensure(self, name: str, *, parent_id: str | None = None) -> dict[str, Any]:
        clean_name = self._required_name(name)
        try:
            return self.resolve(name=clean_name)
        except UICError as exc:
            if exc.code != "INSTITUTION_NOT_FOUND":
                raise
        return self.create(clean_name, parent_id=parent_id)

    def create(
        self,
        name: str,
        *,
        ops_tenant_id: str | None = None,
        parent_id: str | None = None,
        importance_level: int = 1,
        keyword_snapshot_export_enabled: bool = True,
        creation_source: str = "uic",
    ) -> dict[str, Any]:
        with self.repository.transaction() as connection:
            created = self.create_with_connection(
                connection,
                name,
                ops_tenant_id=ops_tenant_id,
                parent_id=parent_id,
                importance_level=importance_level,
                keyword_snapshot_export_enabled=keyword_snapshot_export_enabled,
                creation_source=creation_source,
            )
        institution_id = str(created["institution_id"])
        return self.get(institution_id)

    def get_by_ops_tenant_id(self, ops_tenant_id: str) -> dict[str, Any]:
        clean_ops_id = str(ops_tenant_id or "").strip()
        row = self.repository.fetch_one(
            "SELECT institution_id FROM uic_institutions WHERE ops_tenant_id=?",
            (clean_ops_id,),
        )
        if row is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        return self.get(str(row["institution_id"]))

    def create_with_connection(
        self,
        connection: sqlite3.Connection,
        name: str,
        *,
        ops_tenant_id: str | None = None,
        parent_id: str | None = None,
        importance_level: int = 1,
        keyword_snapshot_export_enabled: bool = True,
        creation_source: str = "uic",
    ) -> dict[str, Any]:
        require_schema = getattr(self.repository, "require_identity_schema", None)
        if require_schema is not None:
            require_schema()
        clean_name = self._required_name(name)
        clean_ops_id = str(ops_tenant_id or "").strip() or None
        clean_parent = str(parent_id or "").strip() or None
        if clean_parent is not None and connection.execute(
            "SELECT 1 FROM uic_institutions WHERE institution_id=?", (clean_parent,)
        ).fetchone() is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="上级机构不存在")
        if type(importance_level) is not int or importance_level not in {1, 2, 3, 4, 5}:
            raise UICError(status=400, code="INVALID_IMPORTANCE_LEVEL", message="机构重要等级必须为1至5级")
        now = utc_now_text()
        institution_id = f"ORG-{uuid.uuid4().hex[:12].upper()}"
        try:
            connection.execute(
                "INSERT INTO uic_institutions("
                "institution_id,name,ops_tenant_id,parent_institution_id,importance_level,keyword_snapshot_export_enabled,creation_source,row_version,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,1,?,?)",
                (institution_id, clean_name, clean_ops_id, clean_parent, importance_level, int(bool(keyword_snapshot_export_enabled)), str(creation_source or "uic").strip(), now, now),
            )
        except sqlite3.IntegrityError as exc:
            if clean_ops_id and connection.execute(
                "SELECT institution_id FROM uic_institutions WHERE ops_tenant_id=?", (clean_ops_id,)
            ).fetchone():
                raise UICError(status=409, code="OPS_TENANT_ID_EXISTS", message="OPS ID 已被其他机构使用") from exc
            raise UICError(status=409, code="INSTITUTION_NAME_EXISTS", message="企业名称已存在") from exc
        return {
            "institution_id": institution_id,
            "name": clean_name,
            "ops_tenant_id": clean_ops_id,
            "parent_institution_id": clean_parent,
            "importance_level": importance_level,
            "keyword_snapshot_export_enabled": bool(keyword_snapshot_export_enabled),
            "creation_source": str(creation_source or "uic").strip(),
            "enabled": True,
            "row_version": 1,
            "created_at": now,
            "updated_at": now,
        }

    def get(self, institution_id: str, *, for_update: bool = False) -> dict[str, Any]:
        clean_id = str(institution_id or "").strip()
        lock = " FOR UPDATE" if for_update and getattr(self.repository, "backend_name", "") == "mariadb" else ""
        row = self.repository.fetch_one(
            "SELECT institution_id,name,ops_tenant_id,parent_institution_id,enabled,importance_level,keyword_snapshot_export_enabled,creation_source,row_version,created_at,updated_at FROM uic_institutions WHERE institution_id=?" + lock,
            (clean_id,),
        )
        if row is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        return self._present(row)

    def update_identity(
        self,
        institution_id: str,
        *,
        name: str | None = None,
        ops_tenant_id: str | None = None,
        update_ops_tenant_id: bool = False,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        with self.repository.transaction() as connection:
            current = self.update_identity_with_connection(
                connection,
                institution_id,
                name=name,
                ops_tenant_id=ops_tenant_id,
                update_ops_tenant_id=update_ops_tenant_id,
                expected_version=expected_version,
            )
        return self.get(str(current["institution_id"]))

    def update_identity_with_connection(
        self,
        connection: sqlite3.Connection,
        institution_id: str,
        *,
        name: str | None = None,
        ops_tenant_id: str | None = None,
        update_ops_tenant_id: bool = False,
        importance_level: int | None = None,
        update_importance: bool = False,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        require_schema = getattr(self.repository, "require_identity_schema", None)
        if require_schema is not None:
            require_schema()
        clean_id = str(institution_id or "").strip()
        row = connection.execute(
            "SELECT institution_id,name,ops_tenant_id,importance_level,row_version "
            "FROM uic_institutions WHERE institution_id=?",
            (clean_id,),
        ).fetchone()
        if row is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        current = dict(row)
        clean_name = current["name"] if name is None else self._required_name(name)
        clean_ops_id = current.get("ops_tenant_id")
        if update_ops_tenant_id:
            clean_ops_id = str(ops_tenant_id or "").strip() or None
        next_importance = int(current.get("importance_level") or 1)
        if update_importance:
            next_importance = int(importance_level or 0)
            if next_importance not in {1, 2, 3, 4, 5}:
                raise UICError(
                    status=400,
                    code="INVALID_IMPORTANCE_LEVEL",
                    message="机构重要等级必须为1至5级",
                )
        params: list[Any] = [clean_name, clean_ops_id, next_importance, utc_now_text(), clean_id]
        sql = (
            "UPDATE uic_institutions SET name=?,ops_tenant_id=?,importance_level=?,"
            "row_version=row_version+1,updated_at=? WHERE institution_id=?"
        )
        if expected_version is not None:
            sql += " AND row_version=?"
            params.append(int(expected_version))
        try:
            cursor = connection.execute(sql, tuple(params))
        except sqlite3.IntegrityError as exc:
            duplicate_ops = clean_ops_id and connection.execute(
                "SELECT 1 FROM uic_institutions WHERE ops_tenant_id=? AND institution_id<>?",
                (clean_ops_id, clean_id),
            ).fetchone()
            if duplicate_ops:
                raise UICError(
                    status=409,
                    code="OPS_TENANT_ID_EXISTS",
                    message="OPS ID 已被其他机构使用",
                ) from exc
            raise UICError(
                status=409,
                code="INSTITUTION_NAME_EXISTS",
                message="企业名称已存在",
            ) from exc
        if cursor.rowcount != 1:
            raise UICError(
                status=409,
                code="INSTITUTION_VERSION_CONFLICT",
                message="机构信息已更新，请刷新后重试",
            )
        if clean_name != current["name"]:
            for table in (
                "uic_institution_profiles",
                "uic_keyword_configs",
                "uic_survey_keywords",
                "uic_survey_queries",
                "uic_service_configs",
                "uic_institution_service_records",
                "uic_query_tasks",
            ):
                connection.execute(
                    f"UPDATE {table} SET org_name=? WHERE institution_id=?",
                    (clean_name, clean_id),
                )
        return {
            "institution_id": clean_id,
            "name": clean_name,
            "ops_tenant_id": clean_ops_id,
            "importance_level": next_importance,
            "row_version": int(current.get("row_version") or 1) + 1,
        }

    def rename(self, institution_id: str, name: str, expected_version: int | None = None) -> dict[str, Any]:
        return self.update_identity(institution_id, name=name, expected_version=expected_version)

    def resolve(
        self,
        *,
        institution_id: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if str(institution_id or "").strip():
            by_id = self.get(str(institution_id))
            if clean_name and self.repository.fetch_one(
                "SELECT institution_id FROM uic_institutions WHERE institution_id=? AND name=? COLLATE NOCASE",
                (by_id["institution_id"], clean_name),
            ) is None:
                raise UICError(status=409, code="INSTITUTION_REFERENCE_CONFLICT", message="机构编号与机构名称指向不同机构")
            return by_id
        if clean_name:
            rows = self.repository.fetch_all(
                "SELECT institution_id FROM uic_institutions WHERE name=? COLLATE NOCASE LIMIT 2",
                (clean_name,),
            )
            if len(rows) > 1:
                raise UICError(status=409, code="INSTITUTION_AMBIGUOUS", message="机构名称不唯一，请使用机构编号")
            if rows:
                return self.get(str(rows[0]["institution_id"]))
        raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")

    def move(self, institution_id: str, parent_id: str | None) -> dict[str, Any]:
        current = self.get(institution_id)
        clean_parent = str(parent_id or "").strip() or None
        if clean_parent is not None:
            self.get(clean_parent)
            if clean_parent == current["institution_id"] or clean_parent in self.descendant_ids(current["institution_id"]):
                raise UICError(
                    status=409,
                    code="INSTITUTION_CYCLE",
                    message="机构上下级关系不能形成循环",
                )
        self.repository.execute(
            "UPDATE uic_institutions SET parent_institution_id=?,updated_at=? WHERE institution_id=?",
            (clean_parent, utc_now_text(), current["institution_id"]),
        )
        return self.get(current["institution_id"])

    def children(self, institution_id: str) -> list[dict[str, Any]]:
        self.get(institution_id)
        rows = self.repository.fetch_all(
            "SELECT institution_id FROM uic_institutions WHERE parent_institution_id=? ORDER BY name COLLATE NOCASE",
            (institution_id,),
        )
        return [self.get(str(row["institution_id"])) for row in rows]

    def descendant_ids(self, institution_id: str) -> list[str]:
        if self.repository.fetch_one(
            "SELECT 1 AS present FROM uic_institutions WHERE institution_id=?",
            (institution_id,),
        ) is None:
            raise UICError(status=404, code="INSTITUTION_NOT_FOUND", message="机构不存在")
        rows = self.repository.fetch_all(
            "WITH RECURSIVE descendants(institution_id) AS ("
            "SELECT institution_id FROM uic_institutions WHERE parent_institution_id=? "
            "UNION ALL "
            "SELECT child.institution_id FROM uic_institutions child JOIN descendants parent ON child.parent_institution_id=parent.institution_id"
            ") SELECT institution_id FROM descendants",
            (institution_id,),
        )
        return [str(row["institution_id"]) for row in rows]

    def require_enabled(self, institution_ids: list[str] | tuple[str, ...] | set[str]) -> None:
        clean_ids = list(dict.fromkeys(str(value or "").strip() for value in institution_ids if str(value or "").strip()))
        if not clean_ids:
            return
        placeholders = ",".join("?" for _ in clean_ids)
        rows = self.repository.fetch_all(
            f"SELECT institution_id,name FROM uic_institutions WHERE institution_id IN ({placeholders}) AND enabled=0 ORDER BY name COLLATE NOCASE",
            tuple(clean_ids),
        )
        if rows:
            names = "、".join(str(row["name"]) for row in rows)
            raise UICError(status=409, code="INSTITUTION_DISABLED", message=f"以下机构已停用：{names}")

    def _present(self, row: dict[str, Any]) -> dict[str, Any]:
        institution_id = str(row["institution_id"])
        path = self._path(institution_id)
        direct_child_count = int(
            self.repository.fetch_one(
                "SELECT COUNT(*) AS count FROM uic_institutions WHERE parent_institution_id=?",
                (institution_id,),
            )["count"]
        )
        enabled = bool(row.get("enabled", 1))
        return {
            "institution_id": institution_id,
            "name": row["name"],
            "org_name": row["name"],
            "ops_tenant_id": row.get("ops_tenant_id"),
            "parent_institution_id": row.get("parent_institution_id"),
            "enabled": enabled,
            "keyword_snapshot_export_enabled": bool(row.get("keyword_snapshot_export_enabled", 1)),
            "creation_source": row.get("creation_source", "uic"),
            "importance_level": int(row.get("importance_level") or 1),
            "row_version": int(row.get("row_version") or 1),
            "path": path,
            "direct_child_count": direct_child_count,
            "descendant_count": len(self.descendant_ids(institution_id)) if direct_child_count else 0,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def _path(self, institution_id: str) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        current_id: str | None = institution_id
        seen: set[str] = set()
        while current_id is not None:
            if current_id in seen:
                raise UICError(status=409, code="INSTITUTION_CYCLE", message="机构上下级关系不能形成循环")
            seen.add(current_id)
            row = self.repository.fetch_one(
                "SELECT institution_id,name,parent_institution_id FROM uic_institutions WHERE institution_id=?",
                (current_id,),
            )
            if row is None:
                break
            result.append({"institution_id": str(row["institution_id"]), "name": str(row["name"])})
            current_id = str(row["parent_institution_id"]) if row.get("parent_institution_id") else None
        result.reverse()
        return result

    @staticmethod
    def _required_name(value: Any) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise UICError(status=400, code="REQUIRED_FIELD", message="机构名称不能为空")
        return clean
