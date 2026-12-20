import asyncio
from contextlib import contextmanager
from datetime import datetime
import logging
import math
import os
import zipfile

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from zalo_bot import Update
from zalo_bot.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes

import bot

bot.DB_FILE = bot.BASE_DIR / "overtime_zalo.db"

ZALO_TOKEN = os.getenv("ZALO_TOKEN")
ZALO_ADMIN_USER_IDS = {
    uid.strip()
    for uid in os.getenv("ZALO_ADMIN_USER_ID", "").split(",")
    if uid.strip()
}
PENDING_DELETE: set[str] = set()

logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")


def _user_id(update: Update) -> str:
    if update.effective_user and update.effective_user.id:
        return str(update.effective_user.id)
    return str(update.message.chat.id)


# --- HANDLERS ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = _user_id(update)
    name = update.effective_user.display_name if update.effective_user and update.effective_user.display_name else "bạn"
    await update.message.reply_text(
        f"Chào {name}! (ID: {uid})\n\n"
        "Cách dùng:\n"
        "• /them [số_giờ] [ngày/tháng] [ghi_chú]\n"
        "• /lichsu - Xem chi tiết tháng hiện tại\n"
        "• /thangtruoc - Xem chi tiết tháng trước\n"
        "• /tuan - Xem giờ tuần này\n"
        "• /xoa - Xóa mục gần nhất hoặc theo ngày\n"
        "• /backup - Tải file dữ liệu thủ công\n"
        "• /check - Kiểm tra trạng thái bot\n"
        "• /xoadulieu - Xóa sạch dữ liệu\n"
        "(Bot tự gửi báo cáo tuần vào 6h Chủ Nhật, báo cáo tháng vào cuối tháng, backup 0h CN)"
    )


async def them(update: Update, context: ContextTypes.DEFAULT_TYPE):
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

    now = datetime.now(bot.VN_TZ)
    parsed_date = bot.parse_date(args[1], now) if len(args) > 1 else None
    entry_date = parsed_date or now
    note = " ".join(args[2 if parsed_date else 1:])

    bot.add_overtime(_user_id(update), hours, note, entry_date)
    await update.message.reply_text(
        f"Đã thêm {bot._fmt_hours(hours)} giờ cho ngày {entry_date.day}-{entry_date.month}-{entry_date.year}."
    )


async def xoa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = _user_id(update)
    args = context.args
    if not args:
        last = bot.get_last_entry(uid)
        if last:
            bot.delete_entry_by_id(last[0])
            await update.message.reply_text("Đã xoá mục nhập gần nhất.")
        else:
            await update.message.reply_text("Không có gì để xoá.")
        return

    target_date = bot.parse_date(args[0], datetime.now(bot.VN_TZ))
    if not target_date:
        await update.message.reply_text("❌ Định dạng ngày không hợp lệ!\nVí dụ: /xoa 10/9")
        return

    deleted_count = bot.delete_entries_by_date(uid, target_date)
    d_formatted = f"{target_date.day}-{target_date.month}-{target_date.year}"
    if deleted_count > 0:
        await update.message.reply_text(f"🗑️ Đã xoá toàn bộ dữ liệu làm thêm trong ngày {d_formatted}.")
    else:
        await update.message.reply_text(f"⚠️ Không tìm thấy dữ liệu nào trong ngày {d_formatted} để xoá.")


async def lichsu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = bot.get_current_month_range()
    summaries = bot.get_daily_summary_in_range(_user_id(update), start_dt, end_dt)
    if not summaries:
        await update.message.reply_text("Chưa có dữ liệu tháng này.")
        return

    lines, total = bot.format_daily_lines(summaries, "{day}-{month}-{year}", bold=False)
    await update.message.reply_text("\n".join(["🔎 Lịch sử tháng này:", *lines, f"\nTổng cộng: {bot._fmt_hours(total)} giờ"]))


async def thangtruoc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = bot.get_last_month_range()
    summaries = bot.get_daily_summary_in_range(_user_id(update), start_dt, end_dt)
    if not summaries:
        await update.message.reply_text(f"Không có dữ liệu làm thêm của tháng {start_dt.month}.")
        return

    lines, total = bot.format_daily_lines(summaries, "{day}-{month}-{year}", bold=False)
    await update.message.reply_text(
        "\n".join([f"⏪ Lịch sử Tháng {start_dt.month}/{start_dt.year}:", *lines, f"\nTổng cộng: {bot._fmt_hours(total)} giờ"])
    )


async def report_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_dt, end_dt = bot.get_current_week_range()
    total = bot.get_hours_in_range(_user_id(update), start_dt, end_dt)
    await update.message.reply_text(f"🗓️ Tuần này: {bot._fmt_hours(total)} giờ.")


@contextmanager
def _backup_zip(db_filename: str):
    # Zalo sendFile rejects .db; wrap snapshot in .zip (officially allowed).
    with bot.backup_snapshot() as snap_path:
        zip_path = snap_path.with_suffix(".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(snap_path, arcname=db_filename)
        yield zip_path


async def backup_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _user_id(update) not in ZALO_ADMIN_USER_IDS:
        await update.message.reply_text("⛔ Bạn không có quyền tải file dữ liệu.")
        return

    try:
        stamp = datetime.now(bot.VN_TZ).strftime("%d_%m_%Y_%H%M")
        with _backup_zip(f"overtime_zalo_backup_{stamp}.db") as zip_path, open(zip_path, "rb") as file:
            await update.message.reply_file(
                file=file,
                file_name=f"overtime_zalo_backup_{stamp}.zip",
                caption="📦 Trọn bộ dữ liệu Zalo của bạn đây!",
            )
    except Exception as e:
        logger.exception("Lỗi khi backup thủ công")
        await update.message.reply_text(f"❌ Lỗi khi backup: {e}")


async def check_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(bot.VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
    if scheduler.running:
        job_info = [
            f"• {job.name}\n  👉 Chạy tiếp: "
            f"{job.next_run_time.strftime('%d/%m/%Y %H:%M:%S') if job.next_run_time else 'Chưa xác định'}"
            for job in scheduler.get_jobs()
        ]
    else:
        job_info = ["⚠️ Scheduler đang dừng hoạt động."]

    await update.message.reply_text(
        f"🤖 Trạng thái Bot Zalo: Đang chạy rất mượt 🟢\n"
        f"🕒 Giờ hệ thống (VN): {now}\n\n"
        f"⏳ Lịch chạy ngầm hiện tại:\n" + "\n".join(job_info)
    )


async def xoadulieu_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    PENDING_DELETE.add(_user_id(update))
    await update.message.reply_text("⚠️ Gõ /xacnhanxoa để xoá VĨNH VIỄN toàn bộ dữ liệu, hoặc /huy để hủy.")


async def xoadulieu_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = _user_id(update)
    if uid not in PENDING_DELETE:
        await update.message.reply_text("⚠️ Gõ /xoadulieu trước khi xác nhận xoá.")
        return
    PENDING_DELETE.discard(uid)
    bot.delete_all_user_data(uid)
    await update.message.reply_text("Đã xoá sạch dữ liệu.")


async def xoadulieu_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = _user_id(update)
    if uid in PENDING_DELETE:
        PENDING_DELETE.discard(uid)
        await update.message.reply_text("Đã huỷ.")


# --- SCHEDULER JOBS ---
async def auto_backup_job(application: Application):
    if not ZALO_ADMIN_USER_IDS:
        logger.warning("Bỏ qua auto backup: chưa cấu hình ZALO_ADMIN_USER_ID.")
        return
    logger.info("Đang chạy gửi Auto Backup hàng tuần (Chủ Nhật)...")
    stamp = datetime.now(bot.VN_TZ).strftime("%d_%m_%Y")
    with _backup_zip(f"overtime_zalo_autobackup_weekly_{stamp}.db") as zip_path:
        for admin_id in ZALO_ADMIN_USER_IDS:
            try:
                with open(zip_path, "rb") as file:
                    await application.bot.send_file(
                        chat_id=admin_id,
                        file=file,
                        file_name=f"overtime_zalo_autobackup_weekly_{stamp}.zip",
                    )
            except Exception as e:
                logger.error("Lỗi gửi auto backup cho %s: %s", admin_id, e)


async def send_weekly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tuần tự động lúc 6h sáng Chủ Nhật...")
    w_start, w_end = bot.get_current_week_range()
    for user_id, w_total in bot.get_totals_by_user_in_range(w_start, w_end):
        msg = (
            f"🌅 Báo cáo tổng kết tuần:\n\n"
            f"• Tuần này bạn đã làm thêm: {bot._fmt_hours(w_total)} giờ\n\n"
            f"Chúc bạn một ngày nghỉ cuối tuần vui vẻ! ☕"
        )
        try:
            await application.bot.send_message(chat_id=str(user_id), text=msg)
        except Exception as e:
            logger.error("Lỗi gửi báo cáo tuần cho %s: %s", user_id, e)


async def send_monthly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tháng tự động lúc 6h sáng ngày cuối tháng...")
    m_start, m_end = bot.get_current_month_range()
    for user_id, summaries in bot.get_daily_summaries_by_user_in_range(m_start, m_end).items():
        lines, total = bot.format_daily_lines(summaries, "Ngày {day}/{month}", bold=False)
        msg = [
            f"📊 Báo cáo tổng kết Tháng {m_start.month}:\n",
            *lines,
            f"\n💰 Tổng số giờ trong tháng: {bot._fmt_hours(total)} giờ\n",
            "Cảm ơn bạn đã nỗ lực làm việc trong tháng qua! 🎉",
        ]
        try:
            await application.bot.send_message(chat_id=str(user_id), text="\n".join(msg))
        except Exception as e:
            logger.error("Lỗi gửi báo cáo tháng cho %s: %s", user_id, e)


async def run_bot(app: Application):
    scheduler.add_job(auto_backup_job, "cron", day_of_week="sun", hour=0, minute=0, args=[app], name="Backup (CN lúc 0:00)")
    scheduler.add_job(send_weekly_report_job, "cron", day_of_week="sun", hour=6, minute=0, args=[app], name="Báo cáo Tuần (CN lúc 6:00)")
    scheduler.add_job(send_monthly_report_job, "cron", day="last", hour=6, minute=0, args=[app], name="Báo cáo Tháng (Ngày cuối tháng 6:00)")
    scheduler.add_job(bot.cleanup_old_data, "cron", hour=0, minute=5, args=[3], name="Dọn dẹp dữ liệu (Mỗi ngày lúc 0:05)")
    scheduler.start()
    logger.info("Zalo Scheduler đã khởi động thành công.")
    try:
        await app._polling_loop()
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


# --- MAIN ---
def main():
    if not ZALO_TOKEN:
        print("LỖI: Chưa có ZALO_TOKEN trong file .env!")
        return
    bot.init_db("TEXT")

    app = ApplicationBuilder().token(ZALO_TOKEN).build()
    for cmd, handler in (
        ("start", start),
        ("them", them),
        ("xoa", xoa),
        ("lichsu", lichsu),
        ("thangtruoc", thangtruoc),
        ("tuan", report_week),
        ("backup", backup_db),
        ("check", check_status),
        ("xoadulieu", xoadulieu_start),
        ("xacnhanxoa", xoadulieu_confirm),
        ("huy", xoadulieu_cancel),
    ):
        app.add_handler(CommandHandler(cmd, handler))

    logger.info("Zalo Bot started...")
    asyncio.run(run_bot(app))


if __name__ == "__main__":
    main()
