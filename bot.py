from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import groupby
import logging
import math
import os
from pathlib import Path
import sqlite3
import tempfile

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, ConversationHandler

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
ADMIN_USER_IDS = {
    int(uid.strip())
    for uid in os.getenv("ADMIN_USER_ID", "").split(",")
    if uid.strip().isdigit()
}

DB_FILE = BASE_DIR / "overtime.db"
VN_TZ = timezone(timedelta(hours=7))  # Asia/Ho_Chi_Minh has fixed UTC+7 (no DST)

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


def _ts(dt: datetime) -> str:
    return dt.isoformat(sep=" ")


def _fmt_hours(hours: float) -> str:
    return f"{round(hours, 2):g}"


@contextmanager
def _db():
    # shortcut: sync sqlite3 in async handlers, move to asyncio.to_thread if concurrent users > ~50
    conn = sqlite3.connect(DB_FILE, timeout=10)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


# --- DATABASE ---
def init_db(user_id_type: str = "INTEGER"):
    if user_id_type not in ("INTEGER", "TEXT"):
        raise ValueError("Invalid user_id_type")
    with _db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS overtime (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id {user_id_type} NOT NULL,
                timestamp DATETIME NOT NULL,
                hours REAL NOT NULL,
                note TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_overtime_user_ts ON overtime (user_id, timestamp)")


def add_overtime(user_id: int, hours: float, note: str, entry_date: datetime | None = None):
    if entry_date is None:
        entry_date = datetime.now(VN_TZ)
    with _db() as conn:
        conn.execute(
            "INSERT INTO overtime (user_id, timestamp, hours, note) VALUES (?, ?, ?, ?)",
            (user_id, _ts(entry_date), hours, note),
        )


def get_hours_in_range(user_id: int, start_dt: datetime, end_dt: datetime) -> float:
    with _db() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(hours), 0.0) FROM overtime WHERE user_id = ? AND timestamp >= ? AND timestamp < ?",
            (user_id, _ts(start_dt), _ts(end_dt)),
        ).fetchone()
    return float(row[0])


def get_last_entry(user_id: int) -> tuple | None:
    # Order by id so /xoa undoes the last entered row even after backdating.
    with _db() as conn:
        return conn.execute(
            "SELECT id, hours, note, timestamp FROM overtime WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()


def delete_entry_by_id(entry_id: int):
    with _db() as conn:
        conn.execute("DELETE FROM overtime WHERE id = ?", (entry_id,))


def delete_entries_by_date(user_id: int, target_date: datetime) -> int:
    day_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    with _db() as conn:
        cur = conn.execute(
            "DELETE FROM overtime WHERE user_id = ? AND timestamp >= ? AND timestamp < ?",
            (user_id, _ts(day_start), _ts(day_end)),
        )
        return cur.rowcount


def get_daily_summary_in_range(user_id: int, start_dt: datetime, end_dt: datetime) -> list[tuple[str, float]]:
    with _db() as conn:
        return conn.execute(
            """SELECT DATE(timestamp, '+7 hours') AS d, SUM(hours)
               FROM overtime
               WHERE user_id = ? AND timestamp >= ? AND timestamp < ?
               GROUP BY d
               ORDER BY d ASC""",
            (user_id, _ts(start_dt), _ts(end_dt)),
        ).fetchall()


def get_totals_by_user_in_range(start_dt: datetime, end_dt: datetime) -> list[tuple[int, float]]:
    with _db() as conn:
        return conn.execute(
            """SELECT user_id, SUM(hours)
               FROM overtime
               WHERE timestamp >= ? AND timestamp < ?
               GROUP BY user_id
               HAVING SUM(hours) > 0""",
            (_ts(start_dt), _ts(end_dt)),
        ).fetchall()


def get_daily_summaries_by_user_in_range(start_dt: datetime, end_dt: datetime) -> dict[int, list[tuple[str, float]]]:
    with _db() as conn:
        rows = conn.execute(
            """SELECT user_id, DATE(timestamp, '+7 hours') AS d, SUM(hours)
               FROM overtime
               WHERE timestamp >= ? AND timestamp < ?
               GROUP BY user_id, d
               ORDER BY user_id, d ASC""",
            (_ts(start_dt), _ts(end_dt)),
        ).fetchall()
    return {uid: [(d, h) for _, d, h in grp] for uid, grp in groupby(rows, key=lambda r: r[0])}


def delete_all_user_data(user_id: int):
    with _db() as conn:
        conn.execute("DELETE FROM overtime WHERE user_id = ?", (user_id,))


def cleanup_old_data(months_to_keep: int = 3):
    cutoff_date = datetime.now(VN_TZ) - timedelta(days=months_to_keep * 30)
    with _db() as conn:
        deleted_rows = conn.execute("DELETE FROM overtime WHERE timestamp < ?", (_ts(cutoff_date),)).rowcount
    if deleted_rows > 0:
        logger.info("Đã tự động dọn dẹp %d bản ghi cũ hơn %d tháng.", deleted_rows, months_to_keep)


@contextmanager
def backup_snapshot():
    # SQLite online backup produces a consistent single file even in WAL mode.
    with tempfile.TemporaryDirectory() as tmpdir:
        snap_path = Path(tmpdir) / "overtime_backup.db"
        src = sqlite3.connect(DB_FILE, timeout=10)
        dst = sqlite3.connect(snap_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        yield snap_path


# --- DATE HELPERS ---
def parse_date(date_str: str, now: datetime) -> datetime | None:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m", "%d-%m"):
        try:
            if "%Y" in fmt:
                parsed = datetime.strptime(date_str, fmt)
            else:
                parsed = datetime.strptime(f"{date_str}/{now.year}", f"{fmt}/%Y")
            return now.replace(year=parsed.year, month=parsed.month, day=parsed.day)
        except ValueError:
            continue
    return None


def get_current_week_range(now: datetime | None = None) -> tuple[datetime, datetime]:
    today = (now or datetime.now(VN_TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_week = today - timedelta(days=today.weekday())
    return start_of_week, start_of_week + timedelta(days=7)


def get_current_month_range(now: datetime | None = None) -> tuple[datetime, datetime]:
    today = now or datetime.now(VN_TZ)
    start = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end


def get_last_month_range(now: datetime | None = None) -> tuple[datetime, datetime]:
    start_current, _ = get_current_month_range(now)
    start_last = (start_current - timedelta(days=1)).replace(day=1)
    return start_last, start_current


def format_daily_lines(summaries: list[tuple[str, float]], bullet_fmt: str, bold: bool = True) -> tuple[list[str], float]:
    lines = []
    total = 0.0
    for d, h in summaries:
        try:
            dt = datetime.strptime(d, "%Y-%m-%d")
            label = bullet_fmt.format(day=dt.day, month=dt.month, year=dt.year)
        except ValueError:
            label = d
        hrs = f"<b>{_fmt_hours(h)}</b>" if bold else _fmt_hours(h)
        lines.append(f"• {label}: {hrs} giờ")
        total += h
    return lines, total


# --- HANDLERS ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_html(
        f"Chào {user.mention_html()}!\n\n"
        "<b>Cách dùng:</b>\n"
        "• <code>/them [số_giờ] [ngày/tháng] [ghi_chú]</code>\n"
        "• <code>/lichsu</code> - Xem chi tiết tháng hiện tại\n"
        "• <code>/thangtruoc</code> - Xem chi tiết tháng trước\n"
        "• <code>/tuan</code> - Xem giờ tuần này\n"
        "• <code>/xoa</code> - Xóa mục gần nhất hoặc theo ngày\n"
        "• <code>/backup</code> - Tải file dữ liệu thủ công\n"
        "• <code>/check</code> - Kiểm tra trạng thái bot\n"
        "• <code>/xoadulieu</code> - Xóa sạch dữ liệu\n"
        "<i>(Bot tự gửi báo cáo tuần vào 6h Chủ Nhật, báo cáo tháng vào cuối tháng, backup 0h CN)</i>"
    )


async def them(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    args = context.args

    if not args:
        await update.message.reply_text("⚠️ Sai cú pháp.\nVí dụ:\n- Hôm nay: /them 2\n- Nhập bù: /them 2 10/9")
        return

    try:
        hours = float(args[0])
        if not math.isfinite(hours) or hours <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Số giờ không hợp lệ!")
        return

    now = datetime.now(VN_TZ)
    parsed_date = parse_date(args[1], now) if len(args) > 1 else None
    entry_date = parsed_date or now
    note = " ".join(args[2 if parsed_date else 1:])

    add_overtime(user_id, hours, note, entry_date)
    await update.message.reply_html(
        f"Đã thêm <b>{_fmt_hours(hours)}</b> giờ cho ngày {entry_date.day}-{entry_date.month}-{entry_date.year}."
    )


async def xoa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    args = context.args

    if not args:
        last = get_last_entry(user_id)
        if last:
            delete_entry_by_id(last[0])
            await update.message.reply_text("Đã xoá mục nhập gần nhất.")
        else:
            await update.message.reply_text("Không có gì để xoá.")
        return

    target_date = parse_date(args[0], datetime.now(VN_TZ))
    if not target_date:
        await update.message.reply_text("❌ Định dạng ngày không hợp lệ!\nVí dụ: /xoa 10/9")
        return

    deleted_count = delete_entries_by_date(user_id, target_date)
    d_formatted = f"{target_date.day}-{target_date.month}-{target_date.year}"
    if deleted_count > 0:
        await update.message.reply_html(f"🗑️ Đã xoá toàn bộ dữ liệu làm thêm trong ngày <b>{d_formatted}</b>.")
    else:
        await update.message.reply_text(f"⚠️ Không tìm thấy dữ liệu nào trong ngày {d_formatted} để xoá.")


async def lichsu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = get_current_month_range()
    summaries = get_daily_summary_in_range(update.effective_user.id, start_dt, end_dt)
    if not summaries:
        await update.message.reply_text("Chưa có dữ liệu tháng này.")
        return

    lines, total = format_daily_lines(summaries, "{day}-{month}-{year}")
    msg = ["🔎 <b>Lịch sử tháng này:</b>", *lines, f"\nTổng cộng: <b>{_fmt_hours(total)}</b> giờ"]
    await update.message.reply_html("\n".join(msg))


async def thangtruoc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = get_last_month_range()
    summaries = get_daily_summary_in_range(update.effective_user.id, start_dt, end_dt)
    if not summaries:
        await update.message.reply_text(f"Không có dữ liệu làm thêm của tháng {start_dt.month}.")
        return

    lines, total = format_daily_lines(summaries, "{day}-{month}-{year}")
    msg = [f"⏪ <b>Lịch sử Tháng {start_dt.month}/{start_dt.year}:</b>", *lines, f"\nTổng cộng: <b>{_fmt_hours(total)}</b> giờ"]
    await update.message.reply_html("\n".join(msg))


async def report_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = get_current_week_range()
    total = get_hours_in_range(update.effective_user.id, start_dt, end_dt)
    await update.message.reply_html(f"🗓️ Tuần này: <b>{_fmt_hours(total)}</b> giờ.")


async def backup_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_USER_IDS:
        await update.message.reply_text("⛔ Bạn không có quyền tải file dữ liệu.")
        return

    try:
        with backup_snapshot() as snap_path, open(snap_path, "rb") as file:
            await update.message.reply_document(
                document=file,
                filename=f"overtime_backup_{datetime.now(VN_TZ).strftime('%d_%m_%Y_%H%M')}.db",
                caption="📦 Trọn bộ dữ liệu của bạn đây!",
            )
    except Exception as e:
        logger.exception("Lỗi khi backup thủ công")
        await update.message.reply_text(f"❌ Lỗi khi backup: {e}")


async def check_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
    if scheduler.running:
        job_info = [
            f"• <b>{job.name}</b>\n  👉 Chạy tiếp: "
            f"{job.next_run_time.strftime('%d/%m/%Y %H:%M:%S') if job.next_run_time else 'Chưa xác định'}"
            for job in scheduler.get_jobs()
        ]
    else:
        job_info = ["⚠️ Scheduler đang dừng hoạt động."]

    await update.message.reply_html(
        f"🤖 <b>Trạng thái Bot: Đang chạy rất mượt 🟢</b>\n"
        f"🕒 Giờ hệ thống (VN): {now}\n\n"
        f"⏳ <b>Lịch chạy ngầm hiện tại:</b>\n" + "\n".join(job_info)
    )


# CONVERSATION XÓA TOÀN BỘ DỮ LIỆU
CONFIRM_DELETE = 0


async def xoadulieu_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("⚠️ Gõ /xacnhanxoa để xoá VĨNH VIỄN toàn bộ dữ liệu, hoặc /huy để hủy.")
    return CONFIRM_DELETE


async def xoadulieu_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    delete_all_user_data(update.effective_user.id)
    await update.message.reply_text("Đã xoá sạch dữ liệu.")
    return ConversationHandler.END


async def xoadulieu_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("Đã huỷ.")
    return ConversationHandler.END


# --- SCHEDULER JOBS ---
async def auto_backup_job(application: Application):
    if not ADMIN_USER_IDS:
        logger.warning("Bỏ qua auto backup: chưa cấu hình ADMIN_USER_ID.")
        return
    logger.info("Đang chạy gửi Auto Backup hàng tuần (Chủ Nhật)...")
    filename = f"overtime_autobackup_weekly_{datetime.now(VN_TZ).strftime('%d_%m_%Y')}.db"
    with backup_snapshot() as snap_path:
        for admin_id in ADMIN_USER_IDS:
            try:
                with open(snap_path, "rb") as file:
                    await application.bot.send_document(chat_id=admin_id, document=file, filename=filename)
            except Exception as e:
                logger.error("Lỗi gửi auto backup cho %s: %s", admin_id, e)


async def send_weekly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tuần tự động lúc 6h sáng Chủ Nhật...")
    w_start, w_end = get_current_week_range()
    for user_id, w_total in get_totals_by_user_in_range(w_start, w_end):
        msg = (
            f"🌅 <b>Báo cáo tổng kết tuần:</b>\n\n"
            f"• Tuần này bạn đã làm thêm: <b>{_fmt_hours(w_total)}</b> giờ\n\n"
            f"Chúc bạn một ngày nghỉ cuối tuần vui vẻ! ☕"
        )
        try:
            await application.bot.send_message(chat_id=user_id, text=msg, parse_mode="HTML")
        except Exception as e:
            logger.error("Lỗi gửi báo cáo tuần cho %s: %s", user_id, e)


async def send_monthly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tháng tự động lúc 6h sáng ngày cuối tháng...")
    m_start, m_end = get_current_month_range()
    for user_id, summaries in get_daily_summaries_by_user_in_range(m_start, m_end).items():
        lines, total = format_daily_lines(summaries, "Ngày {day}/{month}")
        msg = [
            f"📊 <b>Báo cáo tổng kết Tháng {m_start.month}:</b>\n",
            *lines,
            f"\n💰 <b>Tổng số giờ trong tháng: {_fmt_hours(total)} giờ</b>\n",
            "Cảm ơn bạn đã nỗ lực làm việc trong tháng qua! 🎉",
        ]
        try:
            await application.bot.send_message(chat_id=user_id, text="\n".join(msg), parse_mode="HTML")
        except Exception as e:
            logger.error("Lỗi gửi báo cáo tháng cho %s: %s", user_id, e)


scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")


async def post_init(application: Application):
    scheduler.add_job(auto_backup_job, "cron", day_of_week="sun", hour=0, minute=0, args=[application], name="Backup (CN lúc 0:00)")
    scheduler.add_job(send_weekly_report_job, "cron", day_of_week="sun", hour=6, minute=0, args=[application], name="Báo cáo Tuần (CN lúc 6:00)")
    scheduler.add_job(send_monthly_report_job, "cron", day="last", hour=6, minute=0, args=[application], name="Báo cáo Tháng (Ngày cuối tháng 6:00)")
    scheduler.add_job(cleanup_old_data, "cron", hour=0, minute=5, args=[3], name="Dọn dẹp dữ liệu (Mỗi ngày lúc 0:05)")
    scheduler.start()
    logger.info("Scheduler đã khởi động thành công.")


async def post_shutdown(application: Application):
    if scheduler.running:
        scheduler.shutdown(wait=False)


# --- MAIN ---
def main():
    if not TELEGRAM_TOKEN:
        print("LỖI: Chưa có TELEGRAM_TOKEN trong file .env!")
        return
    init_db()

    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("xoadulieu", xoadulieu_start)],
        states={CONFIRM_DELETE: [CommandHandler("xacnhanxoa", xoadulieu_confirm), CommandHandler("huy", xoadulieu_cancel)]},
        fallbacks=[CommandHandler("huy", xoadulieu_cancel)],
    ))
    for cmd, handler in (
        ("start", start),
        ("them", them),
        ("xoa", xoa),
        ("lichsu", lichsu),
        ("thangtruoc", thangtruoc),
        ("tuan", report_week),
        ("backup", backup_db),
        ("check", check_status),
    ):
        app.add_handler(CommandHandler(cmd, handler))

    print("Bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
