#!/usr/bin/env python3
# budget_bot.py — Bot Telegram quản lý thu chi đa ví (Full chức năng, chuẩn Python 3.13)

import os
import re
import sqlite3
import threading
import datetime
from datetime import datetime as dt, date, timedelta, time
from zoneinfo import ZoneInfo
from telegram import Update
from telegram.ext import (
    ApplicationBuilder, ContextTypes,
    CommandHandler, MessageHandler, filters
)

# ================== CẤU HÌNH ==================
DB_PATH = os.environ.get("BUDGET_DB", "budget.db")
TOKEN = "8353974707:AAEvDloYhWQch5RvFtGlho612AKNr0ow0PM"  # ⚠️ Điền token thật vào đây
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
# ==============================================

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
db_lock = threading.Lock()

# ============ KHỞI TẠO DATABASE ==============
def init_db():
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount REAL NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('income','expense')),
            wallet TEXT,
            note TEXT,
            created_at TEXT NOT NULL
        )
        """)
        conn.commit()

        cur.execute("PRAGMA table_info(transactions)")
        cols = [row[1] for row in cur.fetchall()]
        if "wallet" not in cols:
            cur.execute("ALTER TABLE transactions ADD COLUMN wallet TEXT DEFAULT 'khác'")
            conn.commit()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            first_seen TEXT NOT NULL
        )
        """)
        conn.commit()
        print("✅ DB sẵn sàng.")


# ============ CÁC HÀM DATABASE ==============
def remember_user(user_id: int):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "INSERT OR IGNORE INTO users (user_id, first_seen) VALUES (?, ?)",
            (user_id, dt.now(datetime.UTC).isoformat())
        )
        conn.commit()

def get_all_user_ids():
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users")
        return [row[0] for row in cur.fetchall()]

def add_transaction(user_id: int, amount: float, ttype: str,
                    wallet: str = "khác", note: str = "", created_at_iso: str | None = None):
    now_iso = created_at_iso or dt.now(datetime.UTC).isoformat()
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO transactions (user_id, amount, type, wallet, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, amount, ttype, wallet, note, now_iso)
        )
        conn.commit()
        return cur.lastrowid

def list_transactions(user_id: int, limit: int = 20):
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, amount, type, wallet, note, created_at
            FROM transactions
            WHERE user_id = ?
            ORDER BY datetime(created_at) DESC
            LIMIT ?
        """, (user_id, limit))
        return cur.fetchall()

def list_transactions_range(user_id: int, start_iso: str, end_iso: str):
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, amount, type, wallet, note, created_at
            FROM transactions
            WHERE user_id = ? AND created_at >= ? AND created_at < ?
            ORDER BY datetime(created_at)
        """, (user_id, start_iso, end_iso))
        return cur.fetchall()

def opening_balance_until(user_id: int, until_iso: str, wallet: str | None = None):
    with db_lock:
        cur = conn.cursor()
        if wallet:
            cur.execute("""
                SELECT SUM(CASE WHEN type='income' THEN amount ELSE -amount END)
                FROM transactions
                WHERE user_id=? AND wallet=? AND created_at < ?
            """, (user_id, wallet, until_iso))
        else:
            cur.execute("""
                SELECT SUM(CASE WHEN type='income' THEN amount ELSE -amount END)
                FROM transactions
                WHERE user_id=? AND created_at < ?
            """, (user_id, until_iso))
        val = cur.fetchone()[0]
        return val or 0.0

def report_month(user_id: int, year: int, month: int):
    start = date(year, month, 1)
    end = date(year + (month // 12), (month % 12) + 1, 1)
    start_iso = dt(start.year, start.month, start.day, tzinfo=datetime.UTC).isoformat()
    end_iso = dt(end.year, end.month, end.day, tzinfo=datetime.UTC).isoformat()
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            SELECT wallet, type, SUM(amount)
            FROM transactions
            WHERE user_id = ? AND created_at >= ? AND created_at < ?
            GROUP BY wallet, type
        """, (user_id, start_iso, end_iso))
        by_wallet = {}
        for wallet, ttype, s in cur.fetchall():
            by_wallet.setdefault(wallet or "khác", {"income": 0, "expense": 0})
            by_wallet[wallet or "khác"][ttype] = s or 0
    return by_wallet, start_iso, end_iso


# =========== PHÂN TÍCH CÂU NHẬP ==========
WALLETS_KNOWN = {"momo","vietin","vcb","acb","tpbank","cash","mb","bidv","agr","vib","tm"}

def parse_local_timestamp(text: str):
    m = re.search(r"@(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?:\s+(\d{1,2}):(\d{1,2}))?", text)
    if not m: return None, text
    y, mth, d = [int(x) for x in re.split(r"[-/]", m.group(1))]
    hh = int(m.group(2)) if m.group(2) else 0
    mm = int(m.group(3)) if m.group(3) else 0
    local_dt = dt(y, mth, d, hh, mm, tzinfo=TZ)
    created_at_iso = local_dt.astimezone(datetime.UTC).isoformat()
    text_wo = (text[:m.start()] + text[m.end():]).strip()
    return created_at_iso, text_wo

def smart_parse(text: str):
    created_at_iso, text = parse_local_timestamp(text)
    text = text.lower().strip()
    if not text: return None
    wallet = "khác"
    parts = text.split()
    if parts and parts[0] in WALLETS_KNOWN:
        wallet = parts[0]; text = text[len(wallet):].strip()
    if text.startswith("+"): ttype="income"; text=text[1:].strip()
    elif text.startswith("-"): ttype="expense"; text=text[1:].strip()
    else:
        income_kw=["lương","chuyển","nhận","bonus","bán","thưởng","vào"]
        expense_kw=["ăn","mua","xăng","cà phê","đi","nạp","trả","ra","ship"]
        ttype=None
        if any(k in text for k in income_kw): ttype="income"
        elif any(k in text for k in expense_kw): ttype="expense"
    m=re.search(r"(\d+([.,]?\d+)?)(k|nghìn|ngàn|tr|triệu)?",text)
    if not m: return None
    amount=float(m.group(1).replace(",",".")); unit=m.group(3)
    if unit:
        unit=unit.lower()
        if unit.startswith("k") or unit.startswith("ng"): amount*=1000
        elif unit.startswith("tr"): amount*=1_000_000
    note=text[m.end():].strip()
    return {"type":ttype,"amount":amount,"wallet":wallet,"note":note,"created_at_iso":created_at_iso}


# ================ HANDLERS =================
def fmt_local(iso_str: str)->str:
    dt_utc=dt.fromisoformat(iso_str).replace(tzinfo=datetime.UTC)
    return dt_utc.astimezone(TZ).strftime("%Y-%m-%d %H:%M")

async def start(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user; remember_user(user.id)
    msg=("👋 Xin chào! Bot thu chi đã sẵn sàng.\n\n"
         "Ví dụ:\n"
         "• momo +200k khách chuyển\n"
         "• vietin 50k ăn sáng\n"
         "• cash 75k cà phê @2025-11-01 08:15\n\n"
         "Các lệnh:\n"
         "/list — danh sách mới nhất\n"
         "/listfrom YYYY-MM-DD YYYY-MM-DD — liệt kê theo ngày\n"
         "/report — báo cáo tháng\n"
         "/edit <id> <số tiền> [ghi chú]\n"
         "/editdate <id> <YYYY-MM-DD> [HH:MM]\n"
         "/delete <id>\n")
    await update.message.reply_text(msg)

async def unknown(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user; remember_user(user.id)
    data=smart_parse(update.message.text)
    if not data: return await update.message.reply_text("❓ Không hiểu. Ví dụ: momo +200k khách chuyển")
    if not data["type"]: return await update.message.reply_text("❓ Khoản này là thu (+) hay chi (-)?")
    tid=add_transaction(user.id,data["amount"],data["type"],data["wallet"],data["note"],data["created_at_iso"])
    when_text=fmt_local(data["created_at_iso"]) if data["created_at_iso"] else fmt_local(dt.now(datetime.UTC).isoformat())
    await update.message.reply_text(f"✅ #{tid} [{data['wallet']}] {data['type']} {data['amount']:.0f}đ — {data['note'] or ''}\n📅 {when_text}")

async def list_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    limit=int(context.args[0]) if context.args else 10
    rows=list_transactions(user.id,limit)
    if not rows: return await update.message.reply_text("📭 Chưa có giao dịch nào.")
    lines=[f"{_id}. [{wallet}] [{ttype}] {amount:,.0f}đ — {note or ''} ({fmt_local(created)})"
           for _id,amount,ttype,wallet,note,created in rows]
    await update.message.reply_text("\n".join(lines))

async def list_range_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    if len(context.args)<2: return await update.message.reply_text("📅 /listfrom YYYY-MM-DD YYYY-MM-DD")
    try:
        start_local=dt.fromisoformat(context.args[0]).replace(tzinfo=TZ)
        end_local=dt.fromisoformat(context.args[1]).replace(tzinfo=TZ)+timedelta(days=1)
    except:
        return await update.message.reply_text("⚠️ Sai định dạng ngày.")
    rows=list_transactions_range(user.id,start_local.astimezone(datetime.UTC).isoformat(),end_local.astimezone(datetime.UTC).isoformat())
    if not rows: return await update.message.reply_text("📭 Không có giao dịch nào.")
    lines=[f"{_id}. [{wallet}] {ttype}: {amount:,.0f}đ — {note or ''} ({fmt_local(created)})"
           for _id,amount,ttype,wallet,note,created in rows]
    await update.message.reply_text("\n".join(lines))

async def report_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    now_local=dt.now(TZ)
    y,m=(map(int,context.args[0].split("-")) if context.args else (now_local.year,now_local.month))
    by_wallet,start_iso,end_iso=report_month(user.id,y,m)
    if not by_wallet: return await update.message.reply_text("📊 Không có dữ liệu.")
    msg=[f"📆 Báo cáo {y}-{m:02d}\n"]
    for w,sums in by_wallet.items():
        opening=opening_balance_until(user.id,start_iso,w)
        income,expense=sums.get("income",0),sums.get("expense",0)
        closing=opening+income-expense
        msg.append(f"🏦 {w.upper()}:\n 💰Tồn đầu: {opening:,.0f}\n ➕Thu: {income:,.0f}\n ➖Chi: {expense:,.0f}\n 📊Tồn cuối: {closing:,.0f}\n")
    await update.message.reply_text("\n".join(msg))

async def edit_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    if len(context.args)<2: return await update.message.reply_text("⚙️ /edit <id> <số tiền> [ghi chú]")
    tid=int(context.args[0]); new_amount=float(context.args[1])
    new_note=" ".join(context.args[2:]) if len(context.args)>2 else None
    with db_lock:
        cur=conn.cursor()
        if new_note: cur.execute("UPDATE transactions SET amount=?,note=? WHERE id=? AND user_id=?",(new_amount,new_note,tid,user.id))
        else: cur.execute("UPDATE transactions SET amount=? WHERE id=? AND user_id=?",(new_amount,tid,user.id))
        conn.commit()
    await update.message.reply_text(f"✅ Đã sửa #{tid} → {new_amount:,.0f}đ")

async def editdate_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    if len(context.args)<2: return await update.message.reply_text("⚙️ /editdate <id> <YYYY-MM-DD> [HH:MM]")
    tid=int(context.args[0]); ymd=context.args[1]; hhmm=context.args[2] if len(context.args)>2 else "00:00"
    try:
        local_dt=dt.fromisoformat(f"{ymd} {hhmm}").replace(tzinfo=TZ)
        utc_iso=local_dt.astimezone(datetime.UTC).isoformat()
    except:
        return await update.message.reply_text("⚠️ Sai định dạng. /editdate 15 2025-11-01 08:15")
    with db_lock:
        cur=conn.cursor(); cur.execute("UPDATE transactions SET created_at=? WHERE id=? AND user_id=?",(utc_iso,tid,user.id)); conn.commit()
    await update.message.reply_text(f"✅ Đã đổi thời điểm #{tid} → {ymd} {hhmm}")

async def delete_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    user=update.effective_user
    if not context.args: return await update.message.reply_text("⚙️ /delete <id>")
    tid=int(context.args[0])
    with db_lock:
        cur=conn.cursor(); cur.execute("DELETE FROM transactions WHERE id=? AND user_id=?",(tid,user.id)); conn.commit()
    await update.message.reply_text(f"🗑️ Đã xoá giao dịch #{tid}")

async def daily_report_job(context:ContextTypes.DEFAULT_TYPE):
    today_local=dt.now(TZ).date()
    for uid in get_all_user_ids():
        msg=f"🌞 Báo cáo sáng {today_local.strftime('%d/%m/%Y')} — chúc ngày mới tốt lành!"
        try: await context.bot.send_message(chat_id=uid,text=msg)
        except Exception as e: print("Lỗi gửi báo cáo:",e)

# ===================== MAIN =====================
def main():
    if not TOKEN or TOKEN.startswith("THAY_TOKEN"):
        print("⚠️ Điền token thật vào biến TOKEN.")
        return

    init_db()
    app = ApplicationBuilder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("listfrom", list_range_cmd))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("edit", edit_cmd))
    app.add_handler(CommandHandler("editdate", editdate_cmd))
    app.add_handler(CommandHandler("delete", delete_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown))

    if app.job_queue:
        app.job_queue.run_daily(
            daily_report_job,
            time=time(7, 0, 0, tzinfo=TZ),
            name="daily_report_vn"
        )
    else:
        print("⚠️ Chưa có JobQueue. Cài thêm: pip install \"python-telegram-bot[job-queue]\"")

    print("🤖 Bot đang chạy... (Ctrl+C để dừng)")
    app.run_polling()


if __name__ == "__main__":
    main()
