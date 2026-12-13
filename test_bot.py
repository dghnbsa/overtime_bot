from datetime import datetime
from pathlib import Path
import shutil
import sqlite3
import tempfile

import bot


def run_tests():
    # 1. Date parsing edge cases (leap year Feb 29, non-leap rejection, formats)
    leap_now = datetime(2028, 3, 15, 10, 0, tzinfo=bot.VN_TZ)
    assert bot.parse_date("29/2", leap_now).date().isoformat() == "2028-02-29"
    assert bot.parse_date("10-9", leap_now).date().isoformat() == "2028-09-10"
    assert bot.parse_date("05/12/2025", leap_now).date().isoformat() == "2025-12-05"
    non_leap_now = datetime(2026, 3, 15, 10, 0, tzinfo=bot.VN_TZ)
    assert bot.parse_date("29/2", non_leap_now) is None
    assert bot.parse_date("fix bug", non_leap_now) is None

    # 2. Month & week boundaries (including Dec -> Jan rollover)
    dec = datetime(2026, 12, 15, 9, 0, tzinfo=bot.VN_TZ)
    m_start, m_end = bot.get_current_month_range(dec)
    assert (m_start.year, m_start.month, m_end.year, m_end.month) == (2026, 12, 2027, 1)
    w_start, w_end = bot.get_current_week_range(dec)
    assert (w_end - w_start).days == 7 and w_start.weekday() == 0

    # 3. DB operations against a temp copy of real overtime.db (never mutating prod DB)
    orig_db = bot.DB_FILE
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "overtime.db"
        if orig_db.exists():
            shutil.copy2(orig_db, tmp_db)
        bot.DB_FILE = tmp_db
        try:
            bot.init_db()

            # Existing rows from Aug 2026 (uid 764773575: 5h on Aug 20, 3h on Aug 11) must query cleanly
            aug_s, aug_e = bot.get_current_month_range(datetime(2026, 8, 15, tzinfo=bot.VN_TZ))
            if orig_db.exists():
                assert bot.get_hours_in_range(764773575, aug_s, aug_e) == 8.0
                assert bot.get_daily_summary_in_range(764773575, aug_s, aug_e) == [
                    ("2026-08-11", 3.0),
                    ("2026-08-20", 5.0),
                ]

            # Backdating + get_last_entry deletes last INSERTED row (by id), not newest timestamp
            u = 999999
            bot.add_overtime(u, 2.0, "today", datetime(2026, 10, 20, 18, 0, tzinfo=bot.VN_TZ))
            bot.add_overtime(u, 1.5, "backdated", datetime(2026, 10, 5, 18, 0, tzinfo=bot.VN_TZ))
            last = bot.get_last_entry(u)
            assert last[1] == 1.5 and last[2] == "backdated"
            bot.delete_entry_by_id(last[0])

            # Range deletion by date works with index
            assert bot.delete_entries_by_date(u, datetime(2026, 10, 20, 9, 0, tzinfo=bot.VN_TZ)) == 1
            assert bot.delete_entries_by_date(u, datetime(2026, 10, 20, 9, 0, tzinfo=bot.VN_TZ)) == 0

            # Batch report queries + online backup snapshot integrity
            bot.add_overtime(u, 0.1, "", datetime(2026, 11, 2, 10, 0, tzinfo=bot.VN_TZ))
            bot.add_overtime(u, 0.2, "", datetime(2026, 11, 2, 11, 0, tzinfo=bot.VN_TZ))
            nov_s, nov_e = bot.get_current_month_range(datetime(2026, 11, 10, tzinfo=bot.VN_TZ))
            lines, total = bot.format_daily_lines(bot.get_daily_summary_in_range(u, nov_s, nov_e), "{day}-{month}-{year}")
            assert lines == ["• 2-11-2026: <b>0.3</b> giờ"]
            assert bot._fmt_hours(total) == "0.3"
            assert dict(bot.get_totals_by_user_in_range(nov_s, nov_e))[u] > 0.29
            assert u in bot.get_daily_summaries_by_user_in_range(nov_s, nov_e)

            with bot.backup_snapshot() as snap:
                chk = sqlite3.connect(snap)
                assert chk.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                chk.close()
        finally:
            bot.DB_FILE = orig_db

    print("All assertions passed!")


if __name__ == "__main__":
    run_tests()
