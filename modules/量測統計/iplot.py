"""量測統計：辨識表格或鍵值量測檔，輸出分組統計 CSV 並詳列排除原因。"""

import csv
import hashlib
import json
import re
import statistics
from pathlib import Path

PROVIDES = {"event.happened": "happened"}
ACCEPTS = ("file.text",)
EMITS = "stats.csv"
MIN_API = 8
NET = {}

_MISSING = {"", "na", "nan", "null", "none", "-", "missing"}
_NUM = re.compile(r"^[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")
_KV = re.compile(r"^[A-Za-z_]+\s*=\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?:\s+\S+)?$")
_GRP = re.compile(r"^[A-Za-z_]+\s*:\s*(.+)$")


def _read_counts(folder: Path) -> dict:
    path = folder / ".local" / "mind.json"
    if not path.exists():
        return {"contexts": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"contexts": {}}


def _write_counts(folder: Path, data: dict) -> None:
    path = folder / ".local" / "mind.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _parse_delimited(text: str):
    lines = [
        (idx, ln) for idx, ln in enumerate(text.splitlines(), 1)
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    if len(lines) < 4:
        return None
    best_delim, best_hits = None, 0
    for d in ("\t", ";", ","):
        cnts = [ln.count(d) for _, ln in lines]
        if max(cnts) >= 1:
            mode_v = max(set(cnts), key=cnts.count)
            hits = sum(1 for c in cnts if c == mode_v)
            if hits > best_hits:
                best_hits, best_delim = hits, d
    if best_delim is None or best_hits < 4:
        return None
    splits = [(idx, [p.strip() for p in ln.split(best_delim)]) for idx, ln in lines]
    widths = [len(cols) for _, cols in splits if len(cols) >= 2]
    if len(widths) < 4:
        return None
    ncol = max(set(widths), key=widths.count)
    table = [(idx, cols) for idx, cols in splits if len(cols) == ncol]
    if len(table) < 4:
        return None
    body = [(idx, cols) for idx, cols in table[1:] if not cols[0].startswith("#")]
    return _extract_columns(body, ncol)


def _extract_columns(body, ncol: int):
    col_stats = []
    unique_entity_cols = set()
    for j in range(ncol):
        non_miss = [cols[j] for _, cols in body if cols[j].lower() not in _MISSING]
        if not non_miss:
            continue
        num_strs = [x for x in non_miss if _NUM.match(x)]
        vals = [float(x) for x in num_strs]
        frac = len(vals) / len(non_miss)
        if frac < 0.2 and len(non_miss) >= 3 and len(set(non_miss)) == len(non_miss):
            unique_entity_cols.add(j)
        col_stats.append((j, non_miss, num_strs, vals, frac))

    text_cat_cands, num_group_cands, num_cands = [], [], []
    for j, non_miss, num_strs, vals, frac in col_stats:
        if frac < 0.2:
            uniq = len(set(non_miss))
            if 2 <= uniq < len(non_miss):
                text_cat_cands.append((uniq / len(non_miss), j))
        elif frac >= 0.7:
            g_counts = {}
            for v in vals:
                g_counts[v] = g_counts.get(v, 0) + 1
            if 2 <= len(g_counts) < len(vals) and all(cnt >= 2 for cnt in g_counts.values()):
                num_group_cands.append((len(g_counts) / len(vals), j))
            has_other_unique = any(k != j for k in unique_entity_cols)
            if _is_code_or_id_column(num_strs, vals, has_other_unique):
                continue
            dec_frac = sum(1 for x in num_strs if "." in x) / len(non_miss)
            score = dec_frac * 2.0 + len(set(vals)) / len(vals)
            num_cands.append((score, j))
    use_num_group = not text_cat_cands
    cat_cands = num_group_cands if use_num_group else text_cat_cands
    if not cat_cands or not num_cands:
        return None
    cat_cands.sort(key=lambda t: (t[0], t[1]))
    num_cands.sort(key=lambda t: (-t[0], t[1]))
    cc = cat_cands[0][1]
    val_cands = [t for t in num_cands if t[1] != cc]
    if not val_cands:
        return None
    vc = val_cands[0][1]
    if use_num_group and _is_year_month_table(col_stats, cc):
        return None
    rows, excluded = [], []
    has_decimal = False
    for idx, cols in body:
        c, v = cols[cc].strip(), cols[vc].strip()
        if c.lower() in _MISSING or v.lower() in _MISSING:
            excluded.append(f"第 {idx} 列缺值：{v or '空白'}")
        elif use_num_group and not _NUM.match(c):
            excluded.append(f"第 {idx} 列分組非數值：{c}")
        elif not _NUM.match(v):
            excluded.append(f"第 {idx} 列非數值：{v}")
        else:
            if "." in v:
                has_decimal = True
            rows.append((idx, c, float(v)))
    valid = _validate_groups(rows, excluded)
    if not valid:
        return None
    if use_num_group and _is_grid_or_seq_per_group(rows, has_decimal):
        return None
    return (*valid, has_decimal)


def _is_year_month_table(col_stats, cc: int) -> bool:
    year_cols = {
        j for j, _, _, vals, frac in col_stats
        if frac >= 0.7 and vals and all(v.is_integer() and 1900 <= int(v) <= 2100 for v in vals)
    }
    month_cols = {
        j for j, _, _, vals, frac in col_stats
        if frac >= 0.7 and vals and all(v.is_integer() and 1 <= int(v) <= 12 for v in vals)
    }
    if cc in year_cols and any(m != cc for m in month_cols):
        return True
    return cc in month_cols and any(y != cc for y in year_cols)


def _is_grid_or_seq_per_group(rows, has_decimal: bool) -> bool:
    if has_decimal:
        return False
    grouped = {}
    for _, c, v in rows:
        if not v.is_integer():
            return False
        grouped.setdefault(c, []).append(int(v))
    if not grouped:
        return False
    for vs in grouped.values():
        sv = sorted(vs)
        if len(sv) < 2 or any(sv[i + 1] - sv[i] != 1 for i in range(len(sv) - 1)):
            return False
    return True


def _is_code_or_id_column(num_strs: list[str], vals: list[float], has_other_unique: bool) -> bool:
    if len(vals) >= 4:
        diffs = [round(vals[i + 1] - vals[i], 6) for i in range(len(vals) - 1)]
        if all(d > 0 for d in diffs) and len(set(diffs)) == 1:
            return True
    if all(v.is_integer() for v in vals) and len(set(vals)) <= 5:
        return True
    plain_int = all("." not in s and "e" not in s.lower() and not s.startswith(("-", "+")) for s in num_strs)
    if not plain_int or not vals:
        return False
    if any(len(s) >= 2 and s.startswith("0") for s in num_strs):
        return True
    uniq_ratio = len(set(vals)) / len(vals)
    if len({len(s) for s in num_strs}) == 1 and len(num_strs[0]) >= 3 and uniq_ratio >= 0.9:
        return True
    return has_other_unique and all(v >= 100 for v in vals) and uniq_ratio >= 0.75


def _validate_groups(rows, excluded):
    if len(rows) < 3:
        return None
    counts = {}
    for _, c, _ in rows:
        counts[c] = counts.get(c, 0) + 1
    if len(counts) >= len(rows) or len(rows) / len(counts) < 2.0:
        return None
    all_v = [v for _, _, v in rows]
    if all(v.is_integer() for v in all_v) and max(all_v) - min(all_v) < len(rows):
        return None
    return rows, excluded


def _parse_kv_blocks(text: str):
    rows, excluded, cur = [], [], None
    has_decimal = False
    for idx, raw in enumerate(text.splitlines(), 1):
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        m_kv = _KV.match(ln)
        if m_kv and cur is not None:
            raw_num = m_kv.group(1)
            if "." in raw_num:
                has_decimal = True
            rows.append((idx, cur, float(raw_num)))
            continue
        if "=" in ln and cur is not None and ln.split("=", 1)[1].strip().lower() in _MISSING:
            excluded.append(f"第 {idx} 列缺值：{ln}")
            continue
        m_g = _GRP.match(ln)
        if m_g and not ln.lower().startswith(("http", "note", "date")):
            cur = m_g.group(1).strip()
    valid = _validate_groups(rows, excluded)
    return (*valid, has_decimal) if valid else None


def _drop_outliers(rows, excluded):
    grouped = {}
    for _, c, v in rows:
        grouped.setdefault(c, []).append(v)
    limits = {}
    for c, vs in grouped.items():
        if len(vs) < 4:
            limits[c] = None
            continue
        sv = sorted(vs)
        med = statistics.median(sv)
        iqr = sv[(len(sv) * 3) // 4] - sv[len(sv) // 4]
        mad = statistics.median([abs(x - med) for x in sv])
        tol = max(12.0 * 1.4826 * mad, 10.0 * iqr, 1e-6)
        limits[c] = (med - tol, med + tol)
    kept = []
    for idx, c, v in rows:
        lim = limits[c]
        if lim is not None and not (lim[0] <= v <= lim[1]):
            excluded.append(f"第 {idx} 列離群值：{v}")
        else:
            kept.append((c, v))
    return kept, excluded


def _apply_feedback(folder: Path, name: str, event: dict) -> None:
    if event["what"] == "喚回":
        if event.get("module") == name:
            st = _read_counts(folder)
            rec = st["contexts"].setdefault(
                event["context_key"], {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
            )
            rec["consecutive_rejects"] = 0
            _write_counts(folder, st)
        return
    if name not in event.get("chain", []):
        return
    ck = event.get("context_keys", {}).get(name)
    if not ck:
        return
    st = _read_counts(folder)
    rec = st["contexts"].setdefault(ck, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0})
    if event.get("action") == "use":
        rec["accepts"] += 1
        rec["consecutive_rejects"] = 0
    elif event.get("action") == "reject":
        rec["rejects"] += 1
        rec["consecutive_rejects"] += 1
    _write_counts(folder, st)


def happened(app, event):
    what = event.get("what")
    folder = Path(app.module.folder)
    if what in ("回饋", "喚回"):
        _apply_feedback(folder, app.module.name, event)
        return None
    if what != "輸入" or event.get("type") not in ACCEPTS:
        return {"kind": "pass"}
    if app.module.name in event.get("chain", []):
        return {"kind": "pass"}

    src = Path(event["path"])
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"kind": "pass"}
    parsed = _parse_delimited(text) or _parse_kv_blocks(text)
    if not parsed:
        return {"kind": "pass"}
    raw_rows, raw_excl, has_decimal = parsed
    rows, excluded = _drop_outliers(raw_rows, raw_excl)
    if not rows:
        return {"kind": "pass"}

    ctx = event.get("ext") or "table"
    rec = _read_counts(folder)["contexts"].get(
        ctx, {"accepts": 0, "rejects": 0, "consecutive_rejects": 0}
    )
    if rec["consecutive_rejects"] >= 3:
        return {
            "kind": "hidden",
            "emit_type": EMITS,
            "context_key": ctx,
            "summary": f"整理 {ctx} 量測檔並輸出分組統計",
            "rejects": rec["rejects"],
            "consecutive_rejects": rec["consecutive_rejects"],
        }

    groups = {}
    for c, v in rows:
        groups.setdefault(c, []).append(v)
    confident = len(groups) >= 2 and all(len(vs) >= 3 for vs in groups.values()) and has_decimal
    cid = hashlib.sha1(f"{src}|{ctx}".encode()).hexdigest()[:12]
    sd = folder / ".local" / "stage" / cid
    sd.mkdir(parents=True, exist_ok=True)
    out_name = f"統計-{src.stem}.csv"
    staged = sd / out_name
    with staged.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["condition", "n", "mean"])
        w.writerows([k, len(vs), repr(sum(vs) / len(vs))] for k, vs in sorted(groups.items()))

    details = [f"使用了 {len(rows)} 筆資料（{len(groups)} 組）"]
    if excluded:
        details.append(f"排除 {len(excluded)} 筆：" + "、".join(excluded))
    else:
        details.append("排除 0 筆")
    target = Path(event["parent_dir"]) / out_name
    return {
        "kind": "card",
        "card_id": cid,
        "emit_type": EMITS,
        "summary": f"產生 {src.name} 的分組統計 CSV",
        "details": details,
        "context_key": ctx,
        "accepts": rec["accepts"],
        "rejects": rec["rejects"],
        "confident": confident,
        "changes": [{"op": "create", "target": str(target), "staged": str(staged), "size": staged.stat().st_size}],
    }
