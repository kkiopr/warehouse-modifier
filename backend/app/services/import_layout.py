"""Import warehouse layouts from CSV or JSON exports.

CSV (long format, one row per occupied slot):
    # name: Main warehouse            (optional metadata comments)
    # n_aisles: 4
    # slots_per_aisle: 5
    # pitch: 3.0
    # layout_type: comb
    # inactive_slots: 19
    aisle,depth,sku,category
    1,1,SKU-101,0
    1,2,SKU-102,0

- Aisles are 1-based by default and converted to the internal 0-based layout.
  If any row uses aisle 0 it is treated as 0-based; override with
  ``# aisle_base: 0`` or ``# aisle_base: 1``.
- Depths are 1-based from the front cross aisle.
- Grid size is taken from metadata or inferred from the rows present.
- ``category`` is optional; when missing it is inferred from the SKU label.

JSON accepts either the internal ``WarehouseLayout`` schema (``loc0`` +
``sku_catalog``) or a friendlier export shape::

    {
      "name": "Main warehouse",
      "n_aisles": 4,
      "slots_per_aisle": 5,
      "pitch": 3.0,
      "layout_type": "comb",
      "inactive_slots": [19],
      "slots": [
        {"aisle": 1, "depth": 1, "sku": "SKU-101", "category": 0}
      ]
    }
"""
from __future__ import annotations

import csv
import io
import json
import re
import zlib
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from backend.app.schemas import MAX_SKUS, SkuInfo, WarehouseLayout

MAX_IMPORT_ROWS = 20_000

_TRUE = {"true", "1", "yes", "y", "active", "ok", "enabled"}
_FALSE = {"false", "0", "no", "n", "inactive", "blocked", "disabled", "empty"}


class LayoutImportError(ValueError):
    """Raised when an uploaded CSV/JSON layout export cannot be parsed."""


@dataclass
class _RawRow:
    where: str
    aisle: int
    depth: int
    sku: str
    category: str = ""
    active: bool | None = None


def _norm(value: str) -> str:
    return re.sub(r"[\s-]+", "_", str(value).strip().lower()).strip("_")


def _validation_message(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(str(p) for p in err.get("loc", []))
    msg = str(err.get("msg", "invalid value"))
    return f"{loc}: {msg}" if loc else msg


def _parse_int(value: Any, field: str, where: str) -> int:
    if isinstance(value, bool):
        raise LayoutImportError(f"{where}: invalid {field} {value!r}; expected an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise LayoutImportError(f"{where}: invalid {field} {value!r}; expected an integer")
    text = str(value).strip()
    if not text:
        raise LayoutImportError(f"{where}: {field} is required")
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    # Allow location-style labels such as "A01", "A-1", "Bay 3".
    match = re.fullmatch(r"[A-Za-z]+\s*[-_]?\s*0*(\d+)", text)
    if match:
        return int(match.group(1))
    raise LayoutImportError(f"{where}: invalid {field} {value!r}; expected an integer")


def _parse_optional_int(value: Any, field: str, where: str) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _parse_int(value, field, where)


def _parse_active(value: Any, where: str) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise LayoutImportError(
        f"{where}: invalid active/status value {value!r}; use active/inactive or true/false"
    )


def _parse_slot_list(raw: Any, n_slots: int, label: str) -> list[int]:
    if isinstance(raw, list):
        tokens = raw
    else:
        tokens = [t for t in re.split(r"[\s,;]+", str(raw).strip()) if t]
    ids: list[int] = []
    for token in tokens:
        if isinstance(token, bool):
            raise LayoutImportError(f"metadata {label}: invalid slot id {token!r}")
        if isinstance(token, int):
            value = token
        elif isinstance(token, float) and token.is_integer():
            value = int(token)
        else:
            text = str(token).strip()
            if not re.fullmatch(r"\d+", text):
                raise LayoutImportError(
                    f"metadata {label}: invalid slot id {token!r}; expected integers"
                )
            value = int(text)
        if not 0 <= value < n_slots:
            raise LayoutImportError(
                f"metadata {label}: slot {value} is out of range 0..{n_slots - 1}"
            )
        ids.append(value)
    return ids


def _build_layout(
    rows: list[_RawRow],
    meta: dict[str, Any],
    default_name: str,
) -> tuple[WarehouseLayout, list[str], str]:
    if not rows:
        raise LayoutImportError(
            "no occupied SKU placements found; include at least one row with aisle, depth, and sku"
        )

    warnings: list[str] = []
    notes: list[str] = []

    base_raw = meta.get("aisle_base")
    if base_raw is not None and str(base_raw).strip() != "":
        base = _parse_int(base_raw, "aisle_base", "metadata")
        if base not in (0, 1):
            raise LayoutImportError("metadata aisle_base must be 0 or 1")
    else:
        base = 0 if any(row.aisle == 0 for row in rows) else 1
        if base == 1:
            notes.append(
                "Aisles were interpreted as 1-based and converted to the internal 0-based grid "
                "(add '# aisle_base: 0' if your file starts at aisle 0)."
            )

    n_aisles_meta = _parse_optional_int(meta.get("n_aisles"), "n_aisles", "metadata")
    spa_meta = _parse_optional_int(
        meta.get("slots_per_aisle"), "slots_per_aisle", "metadata"
    )

    internal_aisles = [row.aisle - base for row in rows]
    if any(a < 0 for a in internal_aisles):
        raise LayoutImportError(
            f"aisle {min(row.aisle for row in rows)} is invalid for aisle_base={base}"
        )

    max_aisle = max(internal_aisles)
    max_depth = max(row.depth for row in rows)
    if max_depth < 1:
        raise LayoutImportError("depth must be 1 or greater (1-based from the front)")

    n_aisles = n_aisles_meta if n_aisles_meta is not None else max_aisle + 1
    slots_per_aisle = spa_meta if spa_meta is not None else max_depth
    if n_aisles <= 0 or n_aisles > 200:
        raise LayoutImportError(f"n_aisles must be between 1 and 200, got {n_aisles}")
    if slots_per_aisle <= 0 or slots_per_aisle > 500:
        raise LayoutImportError(
            f"slots_per_aisle must be between 1 and 500, got {slots_per_aisle}"
        )
    if n_aisles_meta is None or spa_meta is None:
        notes.append(
            f"Grid size inferred from the rows as {n_aisles} aisles x {slots_per_aisle} depths; "
            "add # n_aisles and # slots_per_aisle metadata if outer rows/columns are empty."
        )

    for row, aisle in zip(rows, internal_aisles):
        if aisle >= n_aisles:
            raise LayoutImportError(
                f"{row.where}: aisle {row.aisle} is outside the {n_aisles}-aisle grid"
            )
        if row.depth > slots_per_aisle:
            raise LayoutImportError(
                f"{row.where}: depth {row.depth} is outside the {slots_per_aisle}-deep grid"
            )

    n_slots = n_aisles * slots_per_aisle
    if n_slots > 100_000:
        raise LayoutImportError(
            f"grid has {n_slots} slots; maximum supported is 100000"
        )

    active_raw = meta.get("active_slots")
    inactive_raw = meta.get("inactive_slots")
    if active_raw is not None and str(active_raw).strip() == "":
        active_raw = None
    if inactive_raw is not None and str(inactive_raw).strip() == "":
        inactive_raw = None
    if active_raw is not None and inactive_raw is not None:
        raise LayoutImportError("metadata may include active_slots or inactive_slots, not both")
    active_set: set[int] | None = None
    if active_raw is not None:
        active_set = set(_parse_slot_list(active_raw, n_slots, "active_slots"))
    elif inactive_raw is not None:
        inactive_ids = set(_parse_slot_list(inactive_raw, n_slots, "inactive_slots"))
        active_set = set(range(n_slots)) - inactive_ids

    def slot_of(row: _RawRow, aisle: int) -> int:
        return aisle * slots_per_aisle + (row.depth - 1)

    occupied_slots: set[int] = set()
    occupied: list[tuple[_RawRow, int, int]] = []
    for row, aisle in zip(rows, internal_aisles):
        slot = slot_of(row, aisle)
        if row.active is False:
            if active_set is None:
                active_set = set(range(n_slots))
            active_set.discard(slot)
            if row.sku:
                warnings.append(
                    f"{row.where}: ignored SKU {row.sku!r} because slot {slot} is marked inactive"
                )
            continue
        if not row.sku:
            continue
        if len(occupied) >= MAX_SKUS:
            raise LayoutImportError(f"too many SKU rows; maximum supported is {MAX_SKUS}")
        if slot in occupied_slots:
            raise LayoutImportError(
                f"{row.where}: duplicate occupied slot {slot} "
                f"(aisle {row.aisle}, depth {row.depth}); each slot may hold at most one SKU"
            )
        if active_set is not None and slot not in active_set:
            raise LayoutImportError(
                f"{row.where}: slot {slot} (aisle {row.aisle}, depth {row.depth}) is marked inactive"
            )
        occupied_slots.add(slot)
        occupied.append((row, slot, aisle))

    if not occupied:
        raise LayoutImportError(
            "no occupied SKU placements found; include at least one row with aisle, depth, and sku"
        )

    active_slots: list[int] | None = None
    if active_set is not None:
        if not active_set:
            raise LayoutImportError("all slots are inactive; at least one active slot is required")
        active_slots = sorted(active_set)
        if len(active_slots) == n_slots:
            active_slots = None

    numeric_categories = {
        int(row.category.strip())
        for row, _, _ in occupied
        if re.fullmatch(r"\d+", row.category.strip())
    }
    string_categories: dict[str, int] = {}
    if numeric_categories:
        next_cat = max(numeric_categories) + 1
    else:
        next_cat = 0
    for row, _, _ in occupied:
        raw_cat = row.category.strip()
        if raw_cat and not re.fullmatch(r"\d+", raw_cat) and raw_cat not in string_categories:
            string_categories[raw_cat] = next_cat
            next_cat += 1

    sku_catalog: list[SkuInfo] = []
    loc0: list[int] = []
    label_counts: dict[str, int] = {}
    inferred_categories = 0
    for index, (row, slot, _) in enumerate(occupied):
        label = row.sku.strip()
        if len(label) > 200:
            raise LayoutImportError(f"{row.where}: SKU label is longer than 200 characters")
        raw_cat = row.category.strip()
        if not raw_cat:
            category = int(zlib.crc32(label.encode("utf-8")) % 8)
            inferred_categories += 1
        elif re.fullmatch(r"\d+", raw_cat):
            category = int(raw_cat)
        else:
            category = string_categories[raw_cat]
        label_counts[label] = label_counts.get(label, 0) + 1
        sku_catalog.append(SkuInfo(id=index, name=label, category=category))
        loc0.append(slot)

    if inferred_categories:
        if inferred_categories == len(occupied):
            notes.append(
                "Categories were inferred from SKU labels because no category values were provided."
            )
        else:
            notes.append(
                f"{inferred_categories} row(s) had no category; those were inferred from SKU labels."
            )
    duplicates = sorted(label for label, count in label_counts.items() if count > 1)
    if duplicates:
        shown = ", ".join(duplicates[:5]) + (" ..." if len(duplicates) > 5 else "")
        notes.append(
            f"Duplicate SKU labels appear in multiple slots and were kept as separate instances: {shown}."
        )

    pitch_raw = meta.get("pitch")
    pitch = 3.0
    if pitch_raw is not None and str(pitch_raw).strip() != "":
        try:
            pitch = float(str(pitch_raw).strip())
        except ValueError as exc:
            raise LayoutImportError("metadata pitch must be a number") from exc
    layout_type = str(meta.get("layout_type") or "comb").strip().lower()
    if layout_type not in ("comb", "custom"):
        raise LayoutImportError("metadata layout_type must be 'comb' or 'custom'")
    name_raw = meta.get("name")
    name = str(name_raw).strip() if name_raw is not None and str(name_raw).strip() else default_name
    name = name[:200]

    try:
        layout = WarehouseLayout(
            name=name,
            layout_type=layout_type,  # type: ignore[arg-type]
            n_aisles=n_aisles,
            slots_per_aisle=slots_per_aisle,
            pitch=pitch,
            active_slots=active_slots,
            loc0=loc0,
            sku_catalog=sku_catalog,
        )
    except ValidationError as exc:
        raise LayoutImportError(f"invalid layout: {_validation_message(exc)}") from exc
    return layout, warnings, " ".join(notes)


def _parse_csv(text: str, default_name: str) -> tuple[WarehouseLayout, list[str], str]:
    meta: dict[str, Any] = {}
    csv_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            body = stripped.lstrip("#").strip()
            match = re.match(r"^([A-Za-z0-9_ -]+?)\s*[:=]\s*(.*)$", body)
            if match:
                meta[_norm(match.group(1))] = match.group(2).strip()
            csv_lines.append("")
        else:
            csv_lines.append(line)

    reader = csv.reader(io.StringIO("\n".join(csv_lines)))
    try:
        header_row: list[str] | None = None
        for row in reader:
            if any(cell.strip() for cell in row):
                header_row = row
                break
    except csv.Error as exc:
        raise LayoutImportError(f"invalid CSV: {exc}") from exc
    if header_row is None:
        raise LayoutImportError("CSV file is empty")

    header = [_norm(cell) for cell in header_row]
    aisle_aliases = {"aisle", "aisle_id", "aisle_no", "aisle_number"}
    depth_aliases = {"depth", "depth_id", "slot_depth", "position", "bay", "column", "col"}
    sku_aliases = {"sku", "sku_id", "sku_code", "item", "item_id", "product", "product_id", "label"}
    category_aliases = {"category", "category_id", "cat"}
    active_aliases = {"active", "is_active", "status"}

    def find_col(aliases: set[str], exclude: set[int] | None = None) -> int | None:
        skip = exclude or set()
        for idx, name in enumerate(header):
            if name in aliases and idx not in skip:
                return idx
        return None

    aisle_col = find_col(aisle_aliases)
    depth_col = find_col(depth_aliases, {aisle_col} if aisle_col is not None else None)
    sku_col = find_col(sku_aliases, {aisle_col, depth_col} - {None})  # type: ignore[arg-type]
    if sku_col is None:
        sku_col = find_col({"name", "sku_name", "description"})
    category_col = find_col(category_aliases)
    active_col = find_col(active_aliases)

    missing = []
    if aisle_col is None:
        missing.append("aisle")
    if depth_col is None:
        missing.append("depth")
    if sku_col is None:
        missing.append("sku")
    if missing:
        raise LayoutImportError(
            "CSV header is missing required column(s): "
            + ", ".join(missing)
            + f"; found: {', '.join(h for h in header if h) or '(none)'}"
        )

    rows: list[_RawRow] = []
    try:
        for row in reader:
            if not any(str(cell).strip() for cell in row):
                continue
            if len(rows) >= MAX_IMPORT_ROWS:
                raise LayoutImportError(f"CSV has too many rows; maximum supported is {MAX_IMPORT_ROWS}")
            where = f"CSV row {reader.line_num}"

            def cell(idx: int | None) -> str:
                if idx is None or idx >= len(row):
                    return ""
                return str(row[idx]).strip()

            active = _parse_active(cell(active_col), where) if active_col is not None else None
            sku = cell(sku_col)
            if not sku and active is not False:
                continue
            aisle = _parse_int(cell(aisle_col), "aisle", where)
            depth = _parse_int(cell(depth_col), "depth", where)
            rows.append(
                _RawRow(
                    where=where,
                    aisle=aisle,
                    depth=depth,
                    sku=sku,
                    category=cell(category_col) if category_col is not None else "",
                    active=active,
                )
            )
    except csv.Error as exc:
        raise LayoutImportError(f"invalid CSV: {exc}") from exc

    return _build_layout(rows, meta, default_name)


def _json_meta_list(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        raw = []
        for item in value:
            if isinstance(item, bool):
                raise LayoutImportError(f"{label} entries must be integer slot ids")
            raw.append(str(item))
        return ",".join(raw)
    return str(value)


def _parse_json(text: str, default_name: str) -> tuple[WarehouseLayout, list[str], str]:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LayoutImportError(
            f"invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}"
        ) from exc
    if not isinstance(obj, dict):
        raise LayoutImportError("JSON root must be an object")

    # Full internal layout export (round-trips WarehouseLayout exactly).
    if "loc0" in obj and "sku_catalog" in obj:
        try:
            layout = WarehouseLayout.model_validate(obj)
        except ValidationError as exc:
            raise LayoutImportError(f"invalid WarehouseLayout JSON: {_validation_message(exc)}") from exc
        if not layout.loc0:
            raise LayoutImportError(
                "layout has no occupied SKU placements; include at least one SKU in loc0/sku_catalog"
            )
        if len(layout.sku_catalog) > MAX_SKUS:
            raise LayoutImportError(f"too many SKUs; maximum supported is {MAX_SKUS}")
        return layout, [], "Imported full WarehouseLayout JSON."

    meta: dict[str, Any] = {}
    for key in (
        "name",
        "n_aisles",
        "slots_per_aisle",
        "pitch",
        "layout_type",
        "aisle_base",
    ):
        if key in obj and obj[key] is not None:
            meta[key] = obj[key]
    if "active_slots" in obj and obj["active_slots"] is not None:
        meta["active_slots"] = _json_meta_list(obj["active_slots"], "active_slots")
    if "inactive_slots" in obj and obj["inactive_slots"] is not None:
        meta["inactive_slots"] = _json_meta_list(obj["inactive_slots"], "inactive_slots")

    slots = None
    for key in ("slots", "placements", "skus", "occupied_slots"):
        if key in obj:
            slots = obj[key]
            break
    if not isinstance(slots, list):
        raise LayoutImportError(
            "JSON must include a 'slots' list of {aisle, depth, sku, category} entries "
            "(or use the full WarehouseLayout format with loc0 and sku_catalog)"
        )
    if len(slots) > MAX_IMPORT_ROWS:
        raise LayoutImportError(f"JSON has too many slots; maximum supported is {MAX_IMPORT_ROWS}")

    rows: list[_RawRow] = []
    for index, item in enumerate(slots):
        where = f"slot {index + 1}"
        if not isinstance(item, dict):
            raise LayoutImportError(f"{where}: expected an object")
        aisle_raw = item.get("aisle", item.get("aisle_id"))
        depth_raw = item.get("depth", item.get("slot_depth", item.get("position")))
        active_raw = item.get("active", item.get("status"))
        active = _parse_active(active_raw, where)
        sku_raw = item.get(
            "sku",
            item.get("sku_id", item.get("label", item.get("name"))),
        )
        sku = "" if sku_raw is None else str(sku_raw).strip()
        if not sku and active is not False:
            continue
        if aisle_raw is None:
            raise LayoutImportError(f"{where}: aisle is required")
        if depth_raw is None:
            raise LayoutImportError(f"{where}: depth is required")
        category_raw = item.get("category", item.get("category_id", item.get("cat", "")))
        rows.append(
            _RawRow(
                where=where,
                aisle=_parse_int(aisle_raw, "aisle", where),
                depth=_parse_int(depth_raw, "depth", where),
                sku=sku,
                category="" if category_raw is None else str(category_raw).strip(),
                active=active,
            )
        )
    return _build_layout(rows, meta, default_name)


def parse_layout_import(
    data: bytes, fmt: str, default_name: str = "imported"
) -> tuple[WarehouseLayout, list[str], str]:
    """Parse CSV/JSON bytes into a validated WarehouseLayout.

    Returns ``(layout, warnings, notes)``.
    """
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LayoutImportError("file must be UTF-8 encoded CSV or JSON") from exc
    if fmt == "csv":
        return _parse_csv(text, default_name)
    if fmt == "json":
        return _parse_json(text, default_name)
    raise LayoutImportError(f"unsupported import format {fmt!r}")
