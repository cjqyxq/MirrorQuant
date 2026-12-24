#!/usr/bin/env python3
import argparse
import datetime
import os
import shutil
import sqlite3
import sys

DEFAULT_DB = os.environ.get("MIRRORQUANT_DB", "/app/data/mirrorquant.db")
DEFAULT_BACKUP_DIR = os.environ.get("MIRRORQUANT_BACKUP_DIR", "/opt/backups/mirrorquant")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="确认式清理 binding_position_progress.review_reason（默认只读预览，需 --apply --yes 才写库）"
    )
    p.add_argument("--db", default=DEFAULT_DB, help=f"SQLite 路径（默认: {DEFAULT_DB}）")
    p.add_argument("--backup-dir", default=DEFAULT_BACKUP_DIR, help=f"备份目录（默认: {DEFAULT_BACKUP_DIR}）")
    p.add_argument("--binding-id", type=int, default=None, help="仅匹配指定 binding_id")
    p.add_argument("--symbol", default=None, help="仅匹配指定 symbol（如 ETHUSDT）")
    p.add_argument("--side", default=None, help="仅匹配指定 position_side（如 SHORT / LONG，忽略大小写）")
    p.add_argument("--include-empty", action="store_true", help="预览时也包含 review_reason 为空的记录")
    p.add_argument("--apply", action="store_true", help="执行写库（必须同时配合 --yes）")
    p.add_argument("--yes", action="store_true", help="确认写库开关")
    return p.parse_args()


def build_filter(args: argparse.Namespace) -> tuple[str, list]:
    clauses = []
    params: list = []

    if args.binding_id is not None:
        clauses.append("binding_id = ?")
        params.append(args.binding_id)
    if args.symbol:
        clauses.append("UPPER(symbol) = UPPER(?)")
        params.append(args.symbol.strip())
    if args.side:
        clauses.append("UPPER(position_side) = UPPER(?)")
        params.append(args.side.strip())
    if not args.include_empty:
        clauses.append("COALESCE(TRIM(review_reason), '') != ''")

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params


def backup_db(db_path: str, backup_dir: str) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.basename(db_path) or "mirrorquant.db"
    dst = os.path.join(backup_dir, f"{base}.bak.{ts}")
    shutil.copy2(db_path, dst)
    return dst


def main() -> int:
    args = parse_args()

    if not os.path.exists(args.db):
        print(f"[ERROR] 数据库不存在: {args.db}", file=sys.stderr)
        return 2

    if args.apply and not args.yes:
        print("[ABORT] 写库必须同时提供 --apply 与 --yes；当前未做任何修改。", file=sys.stderr)
        return 2

    where_sql, params = build_filter(args)

    # 先只读查询预览
    ro_con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    ro_con.row_factory = sqlite3.Row
    rows = ro_con.execute(
        f"""
        SELECT binding_id, symbol, position_side, source_remaining_qty, review_reason
        FROM binding_position_progress
        {where_sql}
        ORDER BY binding_id, symbol, position_side
        """,
        params,
    ).fetchall()
    ro_con.close()

    mode_label = "APPLY_PREVIEW" if args.apply else "DRY_RUN"
    print(f"[{mode_label}] db={args.db} matched={len(rows)}")
    for r in rows:
        reason = (r["review_reason"] or "").replace("\n", " ")
        print(
            f"  bind={r['binding_id']} sym={r['symbol']} side={r['position_side']} "
            f"src_rem={r['source_remaining_qty']} review={reason[:100]}"
        )

    if not args.apply:
        print("[DRY_RUN] 只读预览完成，未修改数据库。如需执行请加 --apply --yes")
        return 0

    if not rows:
        print("[SKIP] 没有匹配的待清理记录，跳过备份与写库。")
        return 0

    bak_path = backup_db(args.db, args.backup_dir)
    print(f"[BACKUP] 已备份至 {bak_path}")

    rw_con = sqlite3.connect(args.db, timeout=30)
    try:
        rw_con.execute("BEGIN IMMEDIATE")
        cur = rw_con.execute(
            f"""
            UPDATE binding_position_progress
            SET review_reason = ''
            {where_sql}
            """,
            params,
        )
        rw_con.commit()
        print(f"[APPLIED] updated_rows={cur.rowcount}")
    except Exception as exc:
        rw_con.rollback()
        print(f"[ERROR] 写库失败已回滚: {exc}", file=sys.stderr)
        return 1
    finally:
        rw_con.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
