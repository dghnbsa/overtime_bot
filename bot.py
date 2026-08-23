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
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", 123456789))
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

def get_all_active_users() -> list[int]:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT DISTINCT user_id FROM overtime")
    users = [row[0] for row in c.fetchall()]
    conn.close()
    return users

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

def get_daily_summary_in_range(user_id: int, start_dt: datetime, end_dt: datetime) -> list[tuple]:
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""SELECT DATE(timestamp), SUM(hours) FROM overtime WHERE user_id = ? AND timestamp >= ? AND timestamp < ? GROUP BY DATE(timestamp) ORDER BY DATE(timestamp) ASC""", (user_id, start_dt, end_dt))
    results = c.fetchall()
    conn.close()
    return results

def delete_all_user_data(user_id: int):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("DELETE FROM overtime WHERE user_id = ?", (user_id,))
    deleted_count = c.rowcount
    conn.commit()
    conn.close()
    return deleted_count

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
        "• <code>/lichsu</code> hoặc <code>/thang</code>\n"
        "• <code>/backup</code> - Tải file dữ liệu thủ công\n"
        "• <code>/xoadulieu</code>\n"
        "<i>(Bot sẽ tự động gửi file backup vào 0h mỗi ngày)</i>"
    )

async def them(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    args = context.args
    
    if len(args) < 1:
        await update.message.reply_text("⚠️ Sai cú pháp.\nVí dụ:\n- Hôm nay: /them 2\n- Nhập bù: /them 2 10/8")
        return
        
    try:
        hours = float(args[0])
        if hours <= 0: raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Số giờ không hợp lệ!")
        return

    entry_date = datetime.now(VN_TZ)
    note_start = 1
    
    if len(args) > 1:
        date_str = args[1]
        for fmt in ("%d/%m", "%d/%m/%Y", "%d-%m"):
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
    await update.message.reply_html(f"Đã thêm <b>{hours}</b> giờ.")

async def xoa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    last = get_last_entry(user_id)
    if last:
        delete_entry_by_id(last[0])
        await update.message.reply_text("Đã xoá mục nhập gần nhất.")
    else: 
        await update.message.reply_text("Không có gì để xoá.")

async def lichsu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    start, end = get_current_month_range()
    summaries = get_daily_summary_in_range(user_id, start, end)
    
    if not summaries:
        await update.message.reply_text("Chưa có dữ liệu tháng này.")
        return
        
    msg = ["🔎 <b>Lịch sử:</b>"]
    total = 0
    for d, h in summaries:
        try:
            date_obj = datetime.strptime(d, "%Y-%m-%d")
            d_formatted = f"{date_obj.day}-{date_obj.month}-{date_obj.year}"
        except ValueError:
            d_formatted = d
            
        msg.append(f"• {d_formatted}: <b>{h}</b> giờ")
        total += h
        
    msg.append(f"Tổng: <b>{total}</b> giờ")
    await update.message.reply_html("\n".join(msg))

async def report_week(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    start, end = get_current_week_range()
    total = get_hours_in_range(user_id, start, end)
    await update.message.reply_html(f"🗓️ Tuần này: <b>{total:.1f}</b> giờ.")

# HÀM BACKUP THỦ CÔNG
async def backup_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id != ADMIN_USER_ID:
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

# HÀM XÓA DỮ LIỆU
CONFIRM_DELETE = 0
async def xoadulieu_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("⚠️ Gõ /xacnhanxoa để xoá VĨNH VIỄN toàn bộ dữ liệu.")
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
    logger.info("Đang chạy gửi Auto Backup lúc 0h...")
    try:
        with open(DB_FILE, 'rb') as file:
            await application.bot.send_document(
                chat_id=ADMIN_USER_ID,
                document=file,
                filename=f"overtime_autobackup_{datetime.now(VN_TZ).strftime('%d_%m_%Y')}.db",
                caption="🌙 [AUTO] Chúc ngủ ngon! Đây là bản sao lưu dữ liệu tự động hằng ngày của bạn."
            )
    except Exception as e:
        logger.error(f"Lỗi khi gửi auto backup: {e}")

scheduler = AsyncIOScheduler(timezone="Asia/Ho_Chi_Minh")

async def post_init(application: Application):
    # Lệnh cron thiết lập chạy lúc 0:00 mỗi ngày
    scheduler.add_job(auto_backup_job, 'cron', hour=0, minute=0, args=[application], name="Auto Backup hàng ngày")
    scheduler.start()
    logger.info("Scheduler đã khởi động với Job Auto Backup.")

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
    app.add_handler(CommandHandler("thang", lichsu))
    app.add_handler(CommandHandler("tuan", report_week))
    app.add_handler(CommandHandler("backup", backup_db))
    
    print("Bot started...")
    app.run_polling()

if __name__ == "__main__":
    main()