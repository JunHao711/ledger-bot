"""One-off tool: turn the old Google-Sheets / Excel expense workbooks into SQL for the `expenses` table.

    python scripts/import_xlsx.py --user 123456789 "2025.xlsx" "2026.xlsx"             # report + expenses_import.sql
    python scripts/import_xlsx.py --user 123456789 "2025.xlsx" "2026.xlsx" --verify    # ...and compare with the database

It READS the workbooks and WRITES a .sql file; it never connects to a database unless you pass --verify (which only
reads). The SQL is loaded with psql (see DEPLOY.md). Needs openpyxl (requirements-tools.txt), not part of the bot image.

What is imported: every month tab (header row starts with "Date"), every row whose first cell is a date, and only the
days that have an amount or a remark. Not imported: other tabs (e.g. "Summary"), the TOTAL row, the free notes below it.
A hand-written note in column I of a day is appended to that day's remarks.
"""
import argparse
import datetime
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

CENT = Decimal("0.01")
FIELDS = ("breakfast", "lunch", "dinner", "other")


class ImportProblem(Exception):
    pass


def money(value, where: str, warnings: list) -> Decimal:
    """A cell -> an exact amount in cents. Empty = 0. Text or negative numbers are refused instead of guessed."""
    if value is None or value == "":
        return Decimal("0.00")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ImportProblem(f"{where}: not a number: {value!r}")
    exact = Decimal(repr(value)).quantize(CENT, rounding=ROUND_HALF_UP)
    if abs(Decimal(repr(value)) - exact) > Decimal("0.0001"):
        warnings.append(f"{where}: {value!r} rounded to {exact}")
    if exact < 0:
        raise ImportProblem(f"{where}: negative amount {value!r}")
    return exact


def read_workbook(path) -> list:
    """-> [{"tab", "days": [day dicts], "warnings": [...], "total_row": {...} or None}, ...] in tab order."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)       # data_only: the stored results of the Total formulas
    months = []
    for ws in wb.worksheets:
        if str(ws["A1"].value).strip() != "Date":           # "Summary" and friends are not month tabs
            continue
        month = {"tab": f"{Path(path).name}:{ws.title}", "days": [], "warnings": [], "total_row": None}
        for r in range(2, ws.max_row + 1):
            row = [c.value for c in ws[r]]
            first = row[0]
            where = f"{ws.title} row {r}"
            if isinstance(first, str) and first.strip().upper() == "TOTAL":
                month["total_row"] = [row[i] if i < len(row) else None for i in range(1, 6)]    # B..F
            if not isinstance(first, (datetime.datetime, datetime.date)):
                continue                                    # TOTAL row, free notes, empty rows
            day = first.date() if isinstance(first, datetime.datetime) else first
            amounts = [money(row[i] if i < len(row) else None, f"{where} {FIELDS[i - 1]}", month["warnings"])
                       for i in range(1, 5)]
            remarks = [str(row[i]).strip() for i in (6, 8) if i < len(row) and row[i] not in (None, "")]
            xlsx_total = row[5] if len(row) > 5 else None
            if isinstance(xlsx_total, (int, float)) and abs(Decimal(repr(xlsx_total)) - sum(amounts)) > Decimal("0.005"):
                month["warnings"].append(f"{where}: Total column says {xlsx_total}, the four amounts add up to {sum(amounts)}")
            elif not isinstance(xlsx_total, (int, float)) and sum(amounts) > 0:
                month["warnings"].append(f"{where} ({day}): the Total cell is empty but the amounts add up to {sum(amounts)}"
                                         " -- the sheet's own totals miss this day; the four amounts are imported")
            month["days"].append({"day": day, "amounts": amounts, "remarks": ", ".join(p for p in remarks if p)})
        months.append(month)
    return months


def keep(day: dict) -> bool:
    return any(a > 0 for a in day["amounts"]) or bool(day["remarks"])


def check_total_row(month: dict) -> None:
    """The sheet's own TOTAL row (B..E = column sums, F = grand total) must agree with the daily rows."""
    row = month["total_row"]
    if not row:
        return
    sums = [sum(d["amounts"][i] for d in month["days"]) for i in range(4)]
    numbers = [x for x in row if isinstance(x, (int, float))]
    if len(numbers) == 1:                    # older sheets keep just the month total in the first cell
        if abs(Decimal(repr(numbers[0])) - sum(sums)) > Decimal("0.005"):
            month["warnings"].append(f"TOTAL row: sheet says {numbers[0]}, the days add up to {sum(sums)}")
        return
    for i, name in enumerate(FIELDS):
        if isinstance(row[i], (int, float)) and abs(Decimal(repr(row[i])) - sums[i]) > Decimal("0.005"):
            month["warnings"].append(f"TOTAL row {name}: sheet says {row[i]}, the days add up to {sums[i]}")
    if isinstance(row[4], (int, float)) and abs(Decimal(repr(row[4])) - sum(sums)) > Decimal("0.005"):
        month["warnings"].append(f"TOTAL row total: sheet says {row[4]}, the days add up to {sum(sums)}")


def sql_text(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def statements(months: list, user_id: int, replace: bool = False) -> list:
    """One INSERT per month tab. Default: days that already exist are left alone (safe to run twice).
    replace=True overwrites them -- only use that BEFORE the bot starts writing expenses to Postgres."""
    conflict = ("ON CONFLICT (telegram_id, day) DO UPDATE SET breakfast = EXCLUDED.breakfast, lunch = EXCLUDED.lunch, "
                "dinner = EXCLUDED.dinner, other = EXCLUDED.other, remarks = EXCLUDED.remarks, updated_at = now()"
                if replace else "ON CONFLICT (telegram_id, day) DO NOTHING")
    out = []
    for month in months:
        rows = [d for d in month["days"] if keep(d)]
        if not rows:
            continue
        values = ",\n".join(f"  ({int(user_id)}, '{d['day'].isoformat()}', {d['amounts'][0]}, {d['amounts'][1]}, "
                            f"{d['amounts'][2]}, {d['amounts'][3]}, {sql_text(d['remarks'])})" for d in rows)
        out.append(f"-- {month['tab']}\nINSERT INTO expenses (telegram_id, day, breakfast, lunch, dinner, other, remarks) VALUES\n"
                   f"{values}\n{conflict};")
    return out


def script_text(months: list, user_id: int, replace: bool = False) -> str:
    return "\n".join(["\\set ON_ERROR_STOP on", "BEGIN;", *statements(months, user_id, replace), "COMMIT;", ""])


def expected_by_month(months: list) -> dict:
    """{ 'YYYY-MM': (rows imported, sum) } -- what the database should hold afterwards."""
    result = {}
    for month in months:
        for d in month["days"]:
            if keep(d):
                key = d["day"].strftime("%Y-%m")
                n, total = result.get(key, (0, Decimal("0.00")))
                result[key] = (n + 1, total + sum(d["amounts"]))
    return result


def check_duplicates(months: list) -> None:
    seen = {}
    for month in months:
        for d in month["days"]:
            if d["day"] in seen and keep(d):
                raise ImportProblem(f"the date {d['day']} appears twice ({seen[d['day']]} and {month['tab']})")
            if keep(d):
                seen[d["day"]] = month["tab"]


def report(months: list) -> str:
    lines = [f"{'tab':40} {'dated':>5} {'imported':>8} {'sum RM':>11}"]
    all_days = all_rows = 0
    all_sum = Decimal("0.00")
    for month in months:
        kept = [d for d in month["days"] if keep(d)]
        total = sum(sum(d["amounts"]) for d in kept)
        lines.append(f"{month['tab']:40} {len(month['days']):5} {len(kept):8} {total:11.2f}")
        for w in month["warnings"]:
            lines.append(f"    ! {w}")
        all_days += len(month["days"]); all_rows += len(kept); all_sum += total
    spending = sum(1 for m in months for d in m["days"] if any(a > 0 for a in d["amounts"]))
    remark_only = sum(1 for m in months for d in m["days"] if keep(d) and not any(a > 0 for a in d["amounts"]))
    lines.append(f"{'TOTAL':40} {all_days:5} {all_rows:8} {all_sum:11.2f}")
    lines.append(f"days with spending: {spending} | days with only a remark: {remark_only} | rows to import: {all_rows}")
    return "\n".join(lines)


def verify(months: list, user_id: int) -> bool:
    """Compare the database (read only) with what the workbooks say, month by month."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from core.database import db_cursor
    expected = expected_by_month(months)
    ok = True
    with db_cursor() as cur:
        cur.execute("SELECT to_char(day, 'YYYY-MM'), count(*), sum(breakfast + lunch + dinner + other) "
                    "FROM expenses WHERE telegram_id = %s GROUP BY 1", (user_id,))
        actual = {k: (n, Decimal(t)) for k, n, t in cur.fetchall()}
    print(f"{'month':8} {'file rows':>9} {'db rows':>8} {'file RM':>11} {'db RM':>11}")
    for key in sorted(set(expected) | set(actual)):
        e, a = expected.get(key, (0, Decimal("0.00"))), actual.get(key, (0, Decimal("0.00")))
        same = e[0] == a[0] and e[1] == a[1]
        ok &= same
        print(f"{key:8} {e[0]:9} {a[0]:8} {e[1]:11.2f} {a[1]:11.2f} {'OK' if same else '<<< MISMATCH'}")
    print("RECONCILED: every month matches" if ok else "NOT RECONCILED")
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--user", type=int, required=True, help="telegram_id that owns these expenses")
    ap.add_argument("--out", default="expenses_import.sql")
    ap.add_argument("--replace", action="store_true", help="overwrite days that already exist (before cutover only)")
    ap.add_argument("--verify", action="store_true", help="compare the database with the files (read only)")
    args = ap.parse_args(argv)
    months = [m for f in args.files for m in read_workbook(f)]
    for m in months:
        check_total_row(m)
    check_duplicates(months)
    print(report(months))
    if args.verify:
        return 0 if verify(months, args.user) else 1
    Path(args.out).write_text(script_text(months, args.user, args.replace), encoding="utf-8")
    print(f"\nwrote {args.out} ({'REPLACE' if args.replace else 'keep existing days'}); nothing was sent to any database")
    return 0


if __name__ == "__main__":
    sys.exit(main())
