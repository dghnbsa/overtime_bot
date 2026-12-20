from datetime import datetime
from pathlib import Path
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

    # 3. DB operations for both Telegram (int ID) and Zalo (str ID)
    orig_db = bot.DB_FILE
    with tempfile.TemporaryDirectory() as tmpdir:
        for db_name, id_type, uid, bold in (
            ("overtime.db", "INTEGER", 999999, True),
            ("overtime_zalo.db", "TEXT", "ae10c58bf9c8109649d9", False),
        ):
            bot.DB_FILE = Path(tmpdir) / db_name
            try:
                bot.init_db(id_type)

                bot.add_overtime(uid, 2.0, "today", datetime(2026, 10, 20, 18, 0, tzinfo=bot.VN_TZ))
                bot.add_overtime(uid, 1.5, "backdated", datetime(2026, 10, 5, 18, 0, tzinfo=bot.VN_TZ))
                last = bot.get_last_entry(uid)
                assert last[1] == 1.5 and last[2] == "backdated"
                bot.delete_entry_by_id(last[0])

                assert bot.delete_entries_by_date(uid, datetime(2026, 10, 20, 9, 0, tzinfo=bot.VN_TZ)) == 1
                assert bot.delete_entries_by_date(uid, datetime(2026, 10, 20, 9, 0, tzinfo=bot.VN_TZ)) == 0

                bot.add_overtime(uid, 0.1, "", datetime(2026, 11, 2, 10, 0, tzinfo=bot.VN_TZ))
                bot.add_overtime(uid, 0.2, "", datetime(2026, 11, 2, 11, 0, tzinfo=bot.VN_TZ))
                nov_s, nov_e = bot.get_current_month_range(datetime(2026, 11, 10, tzinfo=bot.VN_TZ))
                lines, total = bot.format_daily_lines(
                    bot.get_daily_summary_in_range(uid, nov_s, nov_e), "{day}-{month}-{year}", bold=bold
                )
                expected = "• 2-11-2026: <b>0.3</b> giờ" if bold else "• 2-11-2026: 0.3 giờ"
                assert lines == [expected]
                assert bot._fmt_hours(total) == "0.3"
                assert dict(bot.get_totals_by_user_in_range(nov_s, nov_e))[uid] > 0.29
                assert uid in bot.get_daily_summaries_by_user_in_range(nov_s, nov_e)

                with bot.backup_snapshot() as snap:
                    chk = sqlite3.connect(snap)
                    assert chk.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                    chk.close()

                bot.delete_all_user_data(uid)
                assert bot.get_hours_in_range(uid, nov_s, nov_e) == 0.0
            finally:
                bot.DB_FILE = orig_db

    print("All assertions passed!")


if __name__ == "__main__":
    run_tests()
