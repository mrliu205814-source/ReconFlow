"""Strict, preview-first import of institution skill packages."""
from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

from .phishing_skill_service import PhishingSkillService
from .repository import SQLiteUICRepository


def load_package(source: str | Path) -> dict[str, Any]:
    root = Path(source).resolve()
    if not root.is_dir():
        raise ValueError("Skill 来源目录不存在")
    manifest_path = root / "SHA256SUMS.txt"
    checked = set()
    for line in manifest_path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        expected, separator, relative = line.partition("  ")
        file_path = (root / relative).resolve()
        if not separator or len(expected) != 64 or not file_path.is_relative_to(root):
            raise ValueError(f"无效的 Skill 校验项：{relative}")
        if relative == "通用Skill/default.md":
            continue  # Older manifests also list the retired file.
        if not file_path.is_file():
            raise ValueError(f"无效的 Skill 校验项：{relative}")
        if hashlib.sha256(file_path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Skill 文件校验失败：{relative}")
        checked.add(relative)
    if not checked:
        raise ValueError("Skill 校验清单为空")
    if "机构Skill索引.csv" not in checked:
        raise ValueError("Skill 校验清单缺少关键文件")
    with (root / "机构Skill索引.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    dedicated = []
    inheritance = []
    by_source_id = {str(row["机构ID"]): row for row in rows}
    for row in rows:
        category = str(row.get("Skill分类") or "")
        if "专属Skill" in category:
            filename = str(row.get("专属Skill文件") or "")
            relative = f"机构/{int(row['机构ID']):04d}_{row['机构名称']}_{row['机构代码']}/{filename}"
            if filename != "机构专属Skill.md" or relative not in checked:
                raise ValueError(f"专属 Skill 文件与索引不一致：{row['机构名称']}")
            dedicated.append({"name": row["机构名称"], "filename": filename,
                              "content_md": (root / relative).read_text(encoding="utf-8-sig")})
        elif category == "继承机构Skill":
            source_row = by_source_id.get(str(row.get("生效Skill来源机构ID") or ""))
            if not source_row or source_row["机构名称"] != row.get("生效Skill来源机构"):
                raise ValueError(f"继承来源不匹配：{row['机构名称']}")
            inheritance.append({"name": row["机构名称"], "source_name": source_row["机构名称"]})
    return {"dedicated": dedicated, "inheritance": inheritance, "checked_files": len(checked), "source_rows": len(rows)}


def plan_import(repository: SQLiteUICRepository, package: dict[str, Any]) -> dict[str, Any]:
    def resolve(name: str) -> dict[str, Any]:
        matches = [row for row in repository.fetch_all(
            "SELECT institution_id,name,parent_institution_id FROM uic_institutions WHERE name=?", (name,)
        ) if row["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"ReconFlow 机构名称无法唯一匹配：{name}（{len(matches)} 条）")
        return matches[0]

    plan = {"dedicated": [], "inheritance": [],
            "checked_files": package["checked_files"], "source_rows": package["source_rows"]}
    for item in package["dedicated"]:
        row = resolve(item["name"])
        plan["dedicated"].append({**item, "institution_id": row["institution_id"]})
    for item in package["inheritance"]:
        child, source = resolve(item["name"]), resolve(item["source_name"])
        if child["parent_institution_id"] != source["institution_id"]:
            raise ValueError(f"ReconFlow 子机构与来源机构不是直接父子关系：{item['name']}")
        plan["inheritance"].append({**item, "institution_id": child["institution_id"],
                                     "source_institution_id": source["institution_id"]})
    for item in plan["dedicated"]:
        skill_id = f"dedicated:{item['institution_id']}"
        old = repository.fetch_one("SELECT sha256 FROM uic_phishing_skills WHERE skill_id=?", (skill_id,))
        digest = hashlib.sha256(item["content_md"].encode("utf-8")).hexdigest()
        if old and old["sha256"] != digest:
            raise ValueError(f"ReconFlow 已有不同内容，拒绝覆盖：{skill_id}")
    for item in plan["inheritance"]:
        old = repository.fetch_one("SELECT source_institution_id FROM uic_phishing_skill_inheritance WHERE institution_id=?",
                                   (item["institution_id"],))
        if old and old["source_institution_id"] != item["source_institution_id"]:
            raise ValueError(f"ReconFlow 已有其他继承来源：{item['name']}")
    return plan


def apply_import(service: PhishingSkillService, actor: dict[str, Any], plan: dict[str, Any]) -> None:
    repository = service.repository
    with repository.transaction():
        plan_import(repository, plan)
        for item in plan["dedicated"]:
            if not repository.fetch_one("SELECT 1 FROM uic_phishing_skills WHERE skill_id=?", (f"dedicated:{item['institution_id']}",)):
                service.save(actor, item["institution_id"], "dedicated", item["filename"], item["content_md"], 0)
        for item in plan["inheritance"]:
            service.set_inheritance(actor, item["institution_id"], item["source_institution_id"])
