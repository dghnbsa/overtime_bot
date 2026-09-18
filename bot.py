import logging
import sqlite3
import os
from datetime import datetime, timedelta
import asyncio
import pytz
from dotenv import load_dotenv

from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
    ConversationHandler,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
admin_env = os.getenv("ADMIN_USER_ID", "123456789")
ADMIN_USER_IDS = [int(admin_id.strip()) for admin_id in admin_env.split(",") if admin_id.strip().isdigit()]

DB_FILE = "overtime.db"
VN_TZ = pytz.timezone('Asia/Ho_Chi_Minh')

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

# --- CÁC HÀM DATABASE ---
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS overtime (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        timestamp DATETIME NOT NULL,
        hours REAL NOT NULL,
        note TEXT
    )
    """)
    conn.commit()
    conn.close()

def add_overtime(user_id: int, hours: float, note: str, entry_date: datetime = None):
    if entry_date is None:
        entry_date = datetime.now(VN_TZ)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO overtime (user_id, timestamp, hours, note) VALUES (?, ?, ?, ?)", (user_id, entry_date, hours, note))
    conn.commit()
    conn.close()

def get_hours_in_range(user_id: int, start_dt: datetime, end_dt: datetime) -> float:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT SUM(hours) FROM overtime WHERE user_id = ? AND timestamp >= ? AND timestamp < ?", (user_id, start_dt, end_dt))
    result = c.fetchone()[0]
    conn.close()
    return result if result else 0.0

def get_last_entry(user_id: int) -> tuple | None:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT id, hours, note, timestamp FROM overtime WHERE user_id = ? ORDER BY timestamp DESC LIMIT 1", (user_id,))
    result = c.fetchone()
    conn.close()
    return result 

def delete_entry_by_id(entry_id: int):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("DELETE FROM overtime WHERE id = ?", (entry_id,))
    conn.commit()
    conn.close()

def delete_entries_by_date(user_id: int, target_date: datetime) -> int:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    date_str = target_date.strftime("%Y-%m-%d")
    c.execute("DELETE FROM overtime WHERE user_id = ? AND DATE(timestamp, '+7 hours') = ?", (user_id, date_str))
    deleted_count = c.rowcount
    conn.commit()
    conn.close()
    return deleted_count

def get_daily_summary_in_range(user_id: int, start_dt: datetime, end_dt: datetime) -> list[tuple]:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""SELECT DATE(timestamp, '+7 hours'), SUM(hours) 
                 FROM overtime 
                 WHERE user_id = ? AND timestamp >= ? AND timestamp < ? 
                 GROUP BY DATE(timestamp, '+7 hours') 
                 ORDER BY DATE(timestamp, '+7 hours') ASC""", 
              (user_id, start_dt, end_dt))
    results = c.fetchall()
    conn.close()
    return results

def delete_all_user_data(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("DELETE FROM overtime WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def cleanup_old_data(months_to_keep: int = 3):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    cutoff_date = datetime.now(VN_TZ) - timedelta(days=months_to_keep * 30)
    c.execute("DELETE FROM overtime WHERE timestamp < ?", (cutoff_date,))
    deleted_rows = c.rowcount
    conn.commit()
    conn.close()
    if deleted_rows > 0:
        logger.info(f"Đã tự động dọn dẹp {deleted_rows} bản ghi cũ hơn {months_to_keep} tháng.")

def get_all_active_users() -> list[int]:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT DISTINCT user_id FROM overtime")
    users = [row[0] for row in c.fetchall()]
    conn.close()
    return users

# --- CÁC HÀM NGÀY THÁNG ---
def get_current_week_range() -> tuple[datetime, datetime]:
    today = datetime.now(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_week = today - timedelta(days=today.weekday())
    end_of_period = today + timedelta(days=1) 
    return start_of_week, end_of_period

def get_current_month_range() -> tuple[datetime, datetime]:
    today = datetime.now(VN_TZ)
    start_of_month = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start_of_month.month == 12:
        end_of_period = start_of_month.replace(year=today.year+1, month=1)
    else:
        end_of_period = start_of_month.replace(month=today.month+1)
    return start_of_month, end_of_period

def get_last_month_range() -> tuple[datetime, datetime]:
    today = datetime.now(VN_TZ)
    first_day_current_month = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_day_last_month = first_day_current_month - timedelta(days=1)
    first_day_last_month = last_day_last_month.replace(day=1)
    return first_day_last_month, first_day_current_month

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
    
    if len(args) < 1:
        await update.message.reply_text("⚠️ Sai cú pháp.\nVí dụ:\n- Hôm nay: /them 2\n- Nhập bù: /them 2 10/9")
        return
        
    try:
        hours = float(args[0])
        if hours <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Số giờ không hợp lệ!")
        return

    entry_date = datetime.now(VN_TZ)
    note_start = 1
    
    if len(args) > 1:
        date_str = args[1]
        for fmt in ("%d/%m", "%d/%m/%Y", "%d-%m", "%d-%m-%Y"):
            try:
                parsed = datetime.strptime(date_str, fmt)
                year = parsed.year if "%Y" in fmt else entry_date.year
                entry_date = entry_date.replace(year=year, month=parsed.month, day=parsed.day)
                note_start = 2
                break
            except ValueError:
                pass
                
    note = " ".join(args[note_start:])
    add_overtime(user_id, hours, note, entry_date)
    await update.message.reply_html(f"Đã thêm <b>{hours}</b> giờ cho ngày {entry_date.day}-{entry_date.month}-{entry_date.year}.")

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

    date_str = args[0]
    target_date = datetime.now(VN_TZ)
    parsed_successfully = False
    
    for fmt in ("%d/%m", "%d/%m/%Y", "%d-%m", "%d-%m-%Y"):
        try:
            parsed = datetime.strptime(date_str, fmt)
            year = parsed.year if "%Y" in fmt else target_date.year
            target_date = target_date.replace(year=year, month=parsed.month, day=parsed.day)
            parsed_successfully = True
            break
        except ValueError:
            pass
            
    if not parsed_successfully:
        await update.message.reply_text("❌ Định dạng ngày không hợp lệ!\nVí dụ: /xoa 10/9")
        return
        
    deleted_count = delete_entries_by_date(user_id, target_date)
    d_formatted = f"{target_date.day}-{target_date.month}-{target_date.year}"
    
    if deleted_count > 0:
        await update.message.reply_html(f"🗑️ Đã xoá toàn bộ dữ liệu làm thêm trong ngày <b>{d_formatted}</b>.")
    else:
        await update.message.reply_text(f"⚠️ Không tìm thấy dữ liệu nào trong ngày {d_formatted} để xoá.")

async def lichsu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    start, end = get_current_month_range()
    summaries = get_daily_summary_in_range(user_id, start, end)
    
    if not summaries:
        await update.message.reply_text("Chưa có dữ liệu tháng này.")
        return
        
    msg = ["🔎 <b>Lịch sử tháng này:</b>"]
    total = 0
    for d, h in summaries:
        try:
            date_obj = datetime.strptime(d, "%Y-%m-%d")
            d_formatted = f"{date_obj.day}-{date_obj.month}-{date_obj.year}"
        except ValueError:
            d_formatted = d
        msg.append(f"• {d_formatted}: <b>{h}</b> giờ")
        total += h
        
    msg.append(f"\nTổng cộng: <b>{total}</b> giờ")
    await update.message.reply_html("\n".join(msg))

async def thangtruoc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    start, end = get_last_month_range()
    summaries = get_daily_summary_in_range(user_id, start, end)
    
    if not summaries:
        await update.message.reply_text(f"Không có dữ liệu làm thêm của tháng {start.month}.")
        return
        
    msg = [f"⏪ <b>Lịch sử Tháng {start.month}/{start.year}:</b>"]
    total = 0
    for d, h in summaries:
        try:
            date_obj = datetime.strptime(d, "%Y-%m-%d")
            d_formatted = f"{date_obj.day}-{date_obj.month}-{date_obj.year}"
        except ValueError:
            d_formatted = d
        msg.append(f"• {d_formatted}: <b>{h}</b> giờ")
        total += h
        
    msg.append(f"\nTổng cộng: <b>{total}</b> giờ")
    await update.message.reply_html("\n".join(msg))

async def report_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    start, end = get_current_week_range()
    total = get_hours_in_range(user_id, start, end)
    await update.message.reply_html(f"🗓️ Tuần này: <b>{total:.1f}</b> giờ.")

async def backup_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in ADMIN_USER_IDS:
        await update.message.reply_text("⛔ Bạn không có quyền tải file dữ liệu.")
        return
        
    try:
        with open(DB_FILE, 'rb') as file:
            await update.message.reply_document(
                document=file, 
                filename=f"overtime_backup_{datetime.now(VN_TZ).strftime('%d_%m_%Y_%H%M')}.db",
                caption="📦 Trọn bộ dữ liệu của bạn đây!"
            )
    except Exception as e:
        await update.message.reply_text(f"❌ Lỗi khi backup: {e}")

async def check_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
    job_info = []
    if scheduler.running:
        for job in scheduler.get_jobs():
            next_run = job.next_run_time.strftime("%d/%m/%Y %H:%M:%S") if job.next_run_time else "Chưa xác định"
            job_info.append(f"• <b>{job.name}</b>\n  👉 Chạy tiếp: {next_run}")
    else:
        job_info.append("⚠️ Scheduler đang dừng hoạt động.")

    jobs_text = "\n".join(job_info)
    
    await update.message.reply_html(
        f"🤖 <b>Trạng thái Bot: Đang chạy rất mượt 🟢</b>\n"
        f"🕒 Giờ hệ thống (VN): {now}\n\n"
        f"⏳ <b>Lịch chạy ngầm hiện tại:</b>\n{jobs_text}"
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
async def auto_backup_job(application):
    logger.info("Đang chạy gửi Auto Backup hàng tuần (Chủ Nhật)...")
    for admin_id in ADMIN_USER_IDS:
        try:
            with open(DB_FILE, 'rb') as file:
                await application.bot.send_document(
                    chat_id=admin_id,
                    document=file,
                    filename=f"overtime_autobackup_weekly_{datetime.now(VN_TZ).strftime('%d_%m_%Y')}.db"
                )
        except Exception as e:
            logger.error(f"Lỗi gửi auto backup: {e}")

async def send_weekly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tuần tự động lúc 6h sáng Chủ Nhật...")
    users = get_all_active_users()
    w_start, w_end = get_current_week_range()
    
    for user_id in users:
        w_total = get_hours_in_range(user_id, w_start, w_end)
        if w_total > 0:
            msg = (
                f"🌅 <b>Báo cáo tổng kết tuần:</b>\n\n"
                f"• Tuần này bạn đã làm thêm: <b>{w_total:.1f}</b> giờ\n\n"
                f"Chúc bạn một ngày nghỉ cuối tuần vui vẻ! ☕"
            )
            try:
                await application.bot.send_message(chat_id=user_id, text=msg, parse_mode='HTML')
            except Exception as e:
                logger.error(f"Lỗi gửi báo cáo tuần cho {user_id}: {e}")

async def send_monthly_report_job(application: Application):
    logger.info("Đang chạy gửi báo cáo tháng tự động lúc 6h sáng ngày cuối tháng...")
    users = get_all_active_users()
    m_start, m_end = get_current_month_range()
    
    for user_id in users:
        summaries = get_daily_summary_in_range(user_id, m_start, m_end)
        if summaries:
            msg = [f"📊 <b>Báo cáo tổng kết Tháng {m_start.month}:</b>\n"]
            total = 0
            for d, h in summaries:
                try:
                    date_obj = datetime.strptime(d, "%Y-%m-%d")
                    d_formatted = f"{date_obj.day}/{date_obj.month}"
                except ValueError:
                    d_formatted = d
                msg.append(f"• Ngày {d_formatted}: <b>{h}</b> giờ")
                total += h
            
            msg.append(f"\n💰 <b>Tổng số giờ trong tháng: {total:.1f} giờ</b>\n")
            msg.append("Cảm ơn bạn đã nỗ lực làm việc trong tháng qua! 🎉")
            
            try:
                await application.bot.send_message(chat_id=user_id, text="\n".join(msg), parse_mode='HTML')
            except Exception as e:
                logger.error(f"Lỗi gửi báo cáo tháng cho {user_id}: {e}")

scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")

async def post_init(application: Application):
    # Backup: Chạy lúc 0:00 Chủ Nhật hằng tuần
    scheduler.add_job(auto_backup_job, 'cron', day_of_week='sun', hour=0, minute=0, args=[application], name="Backup (CN lúc 0:00)")
    # Báo cáo tuần: Chạy lúc 6:00 sáng Chủ Nhật hằng tuần
    scheduler.add_job(send_weekly_report_job, 'cron', day_of_week='sun', hour=6, minute=0, args=[application], name="Báo cáo Tuần (CN lúc 6:00)")
    # Báo cáo tháng: Chạy lúc 6:00 sáng vào ngày CUỐI CÙNG của tháng
    scheduler.add_job(send_monthly_report_job, 'cron', day='last', hour=6, minute=0, args=[application], name="Báo cáo Tháng (Ngày cuối tháng 6:00)")
    # Dọn dẹp dữ liệu cũ hơn 3 tháng lúc 0:05 mỗi ngày
    scheduler.add_job(cleanup_old_data, 'cron', hour=0, minute=5, args=[3], name="Dọn dẹp dữ liệu (Mỗi ngày lúc 0:05)")
    
    scheduler.start()
    logger.info("Scheduler đã khởi động thành công.")

# --- MAIN ---
def main():
    if not TELEGRAM_TOKEN: 
        print("LỖI: Chưa có TELEGRAM_TOKEN trong file .env!")
        return
    init_db()
    
    app = Application.builder().token(TELEGRAM_TOKEN).post_init(post_init).build()
    
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("xoadulieu", xoadulieu_start)],
        states={CONFIRM_DELETE: [CommandHandler("xacnhanxoa", xoadulieu_confirm), CommandHandler("huy", xoadulieu_cancel)]},
        fallbacks=[CommandHandler("huy", xoadulieu_cancel)],
    ))
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("them", them))
    app.add_handler(CommandHandler("xoa", xoa))
    app.add_handler(CommandHandler("lichsu", lichsu))
    app.add_handler(CommandHandler("thangtruoc", thangtruoc))
    app.add_handler(CommandHandler("tuan", report_week))
    app.add_handler(CommandHandler("backup", backup_db))
    app.add_handler(CommandHandler("check", check_status))
    
    print("Bot started...")
    app.run_polling()

if __name__ == "__main__":
    main()