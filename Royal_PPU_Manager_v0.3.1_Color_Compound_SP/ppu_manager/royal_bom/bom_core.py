"""Royal BOM Inspector: read-only assembly exploration, independent of Qt/pywin32."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
import hashlib
import json
import os
import re
import shutil
import uuid

TOOL_VERSION = "0.2"
ID_RE = re.compile(r"(?<![\w])ID\s*[-_ ]*([0-9]+)(?![0-9])", re.IGNORECASE)
MAX_DEPTH = 35
MAX_NODES = 25000

class SafetyError(RuntimeError):
    pass

class InspectionError(RuntimeError):
    pass


def _path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve(strict=False)


def _within(path: Path, ancestor: Path) -> bool:
    return path == ancestor or ancestor in path.parents


def ensure_safe_paths(source: str | Path, root: str | Path, workspace: str | Path):
    """Defensive path checks. Filesystem ACL is a separate, mandatory guard."""
    source, root, workspace = map(_path, (source, root, workspace))
    if not source.is_file() or source.suffix.lower() != ".asm":
        raise SafetyError("Укажите существующую корневую сборку с расширением .asm")
    if not root.is_dir():
        raise SafetyError("Каталог защищённого архива не существует")
    if not root.name.casefold() == "чертеж2":
        raise SafetyError("Защищённый корень должен указывать именно на папку 'Чертеж2'")
    if _within(workspace, root) or _within(root, workspace):
        raise SafetyError("Рабочая папка не может лежать внутри Чертеж2 или включать Чертеж2")
    if _within(workspace, source.parent) or _within(source.parent, workspace):
        raise SafetyError("Рабочая папка пересекается с каталогом исходной ASM")
    if workspace == workspace.parent:
        raise SafetyError("Нельзя выбирать корень диска в качестве рабочей папки")
    if any(part.casefold() in ("0_архив", "0_архивы") for part in source.parts):
        raise SafetyError("Исходный файл из 0_АРХИВ запрещён")
    if (workspace / "source.asm").resolve(strict=False) == source:
        raise SafetyError("Путь назначения совпал с источником")
    return source, root, workspace


def sha256_of(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for buf in iter(lambda: stream.read(chunk), b""):
            h.update(buf)
    return h.hexdigest()


def prepare_copy(source: str | Path, root: str | Path, workspace: str | Path):
    source, root, workspace = ensure_safe_paths(source, root, workspace)
    token = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    run_dir = workspace / "runs" / token
    # A newly created random run dir, no overwrites, no scanning inside protected root.
    run_dir.mkdir(parents=True, exist_ok=False)
    stage_dir = run_dir / "input"
    stage_dir.mkdir()
    staged = stage_dir / source.name
    shutil.copy2(source, staged)
    source_hash = sha256_of(source)
    staged_hash = sha256_of(staged)
    if source_hash != staged_hash:
        raise SafetyError("Сбой SHA-256: копия не совпадает с исходником")
    return run_dir, staged, source_hash


def extract_id(value: str | None):
    match = ID_RE.search(value or "")
    return match.group(1) if match else None


def try_attr(obj: Any, name: str, default=None):
    try:
        return getattr(obj, name)
    except Exception:
        return default


def as_json(value: Any):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    try:
        return str(value)
    except Exception:
        return "<unreadable COM value>"


def _bool_or_none(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1, -1):
        return bool(value)
    return None


def occurrence_attr(occurrence, *names):
    """Read known published names from Occurrence OR SubOccurrence.

    SubOccurrence exposes SubOccurrenceFileName/SubOccurrenceDocument; fields
    such as Quantity / IncludeInBom may live on ThisAsOccurrence. Never write.
    """
    for obj in (occurrence, try_attr(occurrence, "ThisAsOccurrence")):
        if obj is None:
            continue
        for name in names:
            value = try_attr(obj, name)
            if value is not None:
                return value
    return None


def canonical_occurrence_name(name: str) -> str:
    """Remove Solid Edge instance suffix, e.g. 'Part.par:2' -> 'Part.par'."""
    return re.sub(r":\d+$", "", str(name or "").strip()).casefold()


def is_ppu_leaf(node: dict) -> bool:
    """Classify by *prefix*, not generic mention e.g. 'Клей ППУ'."""
    name = str(node.get("name") or "")
    file = str(node.get("file") or "")
    return bool(re.match(r"^\s*ППУ(?:\s|[_-])", Path(file.replace('\\', '/')).name or name, re.I) or
                re.match(r"^\s*ППУ(?:\s|[_-])", name, re.I))


def collection_iter(collection):
    """COM collections are 1-based. Count may fail: propagate to mark incomplete."""
    count = int(collection.Count)
    if count < 0 or count > MAX_NODES:
        raise InspectionError(f"Некорректный Count коллекции: {count}")
    for i in range(1, count + 1):
        yield collection.Item(i)


class AssemblyInspector:
    def __init__(self, log: Callable[[str], None] = print, max_nodes: int = MAX_NODES):
        self.log = log
        self.max_nodes = max_nodes
        self.nodes: list[dict] = []
        self.warnings: list[str] = []
        self._seen_docs: set[str] = set()

    def warn(self, text: str):
        self.warnings.append(text)
        if len(self.warnings) <= 30:
            self.log("ВНИМАНИЕ: " + text)

    def _walk(self, collection, parent: str, depth: int, ancestors: tuple[str, ...]):
        if depth > MAX_DEPTH:
            self.warn(f"Превышена глубина {MAX_DEPTH}, путь {parent}")
            return
        try:
            iterable = list(collection_iter(collection))
        except Exception as exc:
            self.warn(f"Не удалось прочитать вхождения {parent}: {exc}")
            return
        for number, occurrence in enumerate(iterable, start=1):
            if len(self.nodes) >= self.max_nodes:
                self.warn(f"Достигнут лимит {self.max_nodes} вхождений; анализ неполный")
                return
            name = as_json(try_attr(occurrence, "Name")) or f"Occurrence_{number}"
            path = f"{parent}/{number}:{name}"
            filename = as_json(occurrence_attr(occurrence, "OccurrenceFileName", "SubOccurrenceFileName"))
            subassembly = _bool_or_none(occurrence_attr(occurrence, "Subassembly"))
            ref_only = _bool_or_none(occurrence_attr(occurrence, "ReferenceOnly"))
            include = _bool_or_none(occurrence_attr(occurrence, "IncludeInBom", "IncludeInBOM"))
            suppressed = _bool_or_none(occurrence_attr(occurrence, "Suppressed"))
            quantity = as_json(occurrence_attr(occurrence, "Quantity"))
            status = as_json(occurrence_attr(occurrence, "Status"))
            leaf_id = extract_id(str(filename)) or extract_id(str(name))
            node = {
                "path": path, "level": depth, "name": name,
                "file": filename, "id_hint": leaf_id, "is_subassembly": subassembly,
                "quantity_api_raw": quantity, "reference_only": ref_only,
                "include_in_bom": include, "suppressed": suppressed,
                "status_api_raw": status,
                "children": 0, "children_read": None,
            }
            self.nodes.append(node)
            # Probe SubOccurrences first (the occurrence's context), then linked doc.
            # Under some versions SubOccurrences may not be present or valid.
            children = None
            if subassembly is not False:
                sub = try_attr(occurrence, "SubOccurrences")
                if sub is not None:
                    try:
                        if int(sub.Count) > 0:
                            children = sub
                    except Exception:
                        pass
                if children is None and subassembly is not False:
                    linked = occurrence_attr(occurrence, "OccurrenceDocument", "SubOccurrenceDocument")
                    if linked is not None:
                        children = try_attr(linked, "Occurrences")
            if children is not None:
                identity = (str(filename) or name).lower()
                if identity in ancestors:
                    self.warn(f"Циклическая ссылка на сборку: {path}")
                    node["children_read"] = False
                else:
                    prior = len(self.nodes)
                    self._walk(children, path, depth + 1, (*ancestors, identity))
                    node["children"] = len(self.nodes) - prior
                    node["children_read"] = True
            elif subassembly:
                node["children_read"] = False
                self.warn(f"У подсборки недоступна коллекция компонентов (возможно, пустая сборка): {path}")

    def inspect(self, document):
        self.nodes.clear()
        self.warnings.clear()
        root_collection = try_attr(document, "Occurrences")
        if root_collection is None:
            raise InspectionError("У ASM нет доступной коллекции Occurrences")
        self._walk(root_collection, "ROOT", 0, ())
        if not self.nodes:
            self.warn("Ни одного вхождения не найдено")
        self.log(f"Прочитано вхождений: {len(self.nodes)}")
        leaves = [n for n in self.nodes if n["is_subassembly"] is False and n["children"] == 0]
        unknown_types = sum(n["is_subassembly"] is None for n in self.nodes)
        if unknown_types:
            self.warn(f"Не удалось установить тип {unknown_types} вхождений; они не считаются подтверждёнными деталями")
        groups = {}
        for node in leaves:
            # Count is the number of individual Occurrence nodes. No implicit Quantity multiplication.
            canonical = str(node["file"]).strip().casefold() if node["file"] else canonical_occurrence_name(node["name"])
            key = (node["id_hint"], canonical)
            row = groups.setdefault(key, {"id_hint": node["id_hint"], "file": node["file"],
                                          "name_hint": canonical_occurrence_name(node["name"]), "occurrences_seen": 0,
                                          "bom_inclusion_verified": True, "paths": []})
            row["occurrences_seen"] += 1
            row["paths"].append(node["path"])
            if node["include_in_bom"] is not True or node["reference_only"] is not False or node["suppressed"] is not False:
                row["bom_inclusion_verified"] = False
        # Diagnostic suggestions only: never conflate detected instances with an approved BOM.
        ppu_leaves = [n for n in leaves if is_ppu_leaf(n)]
        ppu_by_id = {}
        for n in ppu_leaves:
            identity = n["id_hint"] or f"NO_ID:{canonical_occurrence_name(n['name'])}"
            row = ppu_by_id.setdefault(identity, {"id_hint": n["id_hint"],
                "example_name": canonical_occurrence_name(n["name"]), "instances_seen": 0,
                "bom_inclusion_verified": True, "paths": []})
            row["instances_seen"] += 1
            row["paths"].append(n["path"])
            if n["include_in_bom"] is not True or n["reference_only"] is not False or n["suppressed"] is not False:
                row["bom_inclusion_verified"] = False
        # no "verified BOM" guarantee if missing properties or inaccessible children.
        return {
            "version": TOOL_VERSION,
            "status": "PARTIAL" if self.warnings else "OBSERVED_NOT_VALIDATED",
            "mode": "assembly_occurrence_inspection_not_approved_bom",
            "nodes": self.nodes,
            "candidate_leaf_groups": sorted(groups.values(), key=lambda r: (str(r["id_hint"] or ""), str(r["file"]))),
            "ppu_candidates": sorted(ppu_by_id.values(), key=lambda r: str(r["id_hint"] or "")),
            "stats": {
                "ppu_instances_seen": len(ppu_leaves),
                "ppu_unique_id_hints": len(set(n["id_hint"] for n in ppu_leaves if n["id_hint"])),
                "nested_nodes_without_filename": sum(n["level"] > 0 and not n["file"] for n in self.nodes),
                "occurrence_nodes": len(self.nodes),
                "leaf_nodes": len(leaves),
                "subassembly_nodes": sum(n["is_subassembly"] is True for n in self.nodes),
                "unknown_inclusion": sum(n["include_in_bom"] is None for n in self.nodes),
                "missing_id_hints": sum(n["id_hint"] is None for n in leaves),
                "unread_subassemblies": sum(n["children_read"] is False for n in self.nodes),
                "unknown_node_types": unknown_types,
            },
            "warnings": self.warnings,
        }


def write_json_atomic(run_dir: Path, payload: dict, filename="bom_inspection.json"):
    """Atomic within external workspace only; caller supplied trusted run directory."""
    out = run_dir / filename
    tmp = run_dir / (filename + ".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
    tmp.replace(out)
    return out
