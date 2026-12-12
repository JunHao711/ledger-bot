"""/guide — the help menu and its topic texts."""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.common import approved_only


GUIDE_MENU_TEXT = (
    "📖 *Expense Bot Guide*\n"
    "📖 *使用指南*\n\n"
    "Select a topic to learn more:\n"
    "选择一个主题了解更多："
)


GUIDE_TOPICS = {
    "guide_log": (
        "💰 *Logging Expenses / 记录开销*\n\n"
        "Just type naturally — the bot understands!\n"
        "直接自然地输入，机器人会自动理解！\n\n"
        "*Examples / 例子:*\n"
        "• `lunch nasi lemak 8, dinner mamak 15`\n"
        "• `早餐麦当劳 12块`\n"
        "• `breakfast 6, lunch 10, dinner 20`\n"
        "• `吃了nasi lemak 8块，晚上mamak 15`\n\n"
        "Supported meals / 支持的餐食:\n"
        "🌅 Breakfast / 早餐\n"
        "☀️ Lunch / 午餐\n"
        "🌙 Dinner / 晚餐"
    ),
    "guide_date": (
        "📅 *Date Flexibility / 日期灵活性*\n\n"
        "You can log expenses for any day!\n"
        "你可以记录任何一天的开销！\n\n"
        "*Examples / 例子:*\n"
        "• `yesterday lunch 12` — logs to yesterday\n"
        "• `昨天忘记记了，午餐23块` — 记录到昨天\n"
        "• `tomorrow breakfast 8` — logs to tomorrow\n"
        "• `明天早餐预算8块` — 记录到明天\n\n"
        "Supported dates / 支持的日期:\n"
        "• today / 今天\n"
        "• yesterday / 昨天\n"
        "• tomorrow / 明天\n"
        "• last Monday / 上周一\n"
        "• specific date: `2026-05-20`"
    ),
    "guide_multi": (
        "📦 *Multiple Expenses / 多项开销*\n\n"
        "Log everything in one message!\n"
        "一条消息记录所有开销！\n\n"
        "*Examples / 例子:*\n"
        "• `breakfast 6, lunch nasi lemak 8, dinner mamak 15`\n"
        "• `早餐6块，午餐8块，晚餐15块`\n"
        "• `lunch 10, grab to work 12, bought gift 50`\n\n"
        "The bot will parse all items at once.\n"
        "机器人会一次性解析所有项目。"
    ),
    "guide_other": (
        "🧾 *Other Expenses / 其他开销*\n\n"
        "Any non-meal expense goes into Other!\n"
        "非餐食开销会自动归入其他类别！\n\n"
        "*Examples / 例子:*\n"
        "• `grab to work 12` → transport / 交通\n"
        "• `netflix 45` → subscription / 订阅\n"
        "• `gym 108` → health / 健康\n"
        "• `bought gift 50` → shopping / 购物\n"
        "• `grab 12, shopee 80` → both logged, total RM92\n\n"
        "Multiple others in one message are combined.\n"
        "多个其他开销会合并记录，显示明细。"
    ),
    "guide_query": (
        "🔍 *Querying Expenses / 查询开销*\n\n"
        "Ask the bot about your spending anytime!\n"
        "随时问机器人你的开销情况！\n\n"
        "*Examples / 例子:*\n"
        "• `how much today?`\n"
        "• `今天花了多少？`\n"
        "• `yesterday summary`\n"
        "• `昨天的开销`\n"
        "• `what did I spend last Monday?`\n"
        "• `this month summary` / `这个月总结`\n"
        "• `上个月花了多少`\n\n"
        "The bot will show a full breakdown with total.\n"
        "机器人会显示完整明细和总额。\n\n"
        "A monthly summary also compares with last month and adds AI advice.\n"
        "月度总结会跟上个月比较，并附上 AI 理财建议。"
    ),
    "guide_edit": (
        "✏️ *Editing Entries / 修改记录*\n\n"
        "Changed your mind? Just say so!\n"
        "改变主意了？直接说就好！\n\n"
        "*Examples / 例子:*\n"
        "• `change lunch to 12`\n"
        "• `把午餐改成12块`\n"
        "• `update dinner to 20`\n"
        "• `yesterday dinner was actually 25`\n\n"
        "If a conflict is detected, the bot will ask:\n"
        "如果检测到冲突，机器人会询问：\n"
        "♻️ Replace / 替换\n"
        "➕ Add on / 累加\n"
        "⏭️ Keep old / 保留原值\n\n"
        "`/undo` — reverse your last save / 撤销上一次保存"
    ),
    "guide_delete": (
        "🗑️ *Deleting Entries / 删除记录*\n\n"
        "Made a mistake? Delete it!\n"
        "记错了？删除就好！\n\n"
        "*Examples / 例子:*\n"
        "• `delete my lunch today`\n"
        "• `删除今天的午餐`\n"
        "• `remove breakfast yesterday`\n"
        "• `clear all my expenses today`\n"
        "• `清空今天所有记录`\n\n"
        "The bot always confirms before deleting.\n"
        "机器人删除前一定会先确认。"
    ),
    "guide_bills": (
        "🔁 *Monthly Bills / 每月固定开销*\n\n"
        "Logged automatically every month.\n"
        "每个月自动记账。\n\n"
        "• `/addrecurring gym 108 1` — name, amount, day (1-28)\n"
        "  名字（一个词）、金额、几号\n"
        "• `/listrecurring` — list / 查看\n"
        "• `/delrecurring gym` — remove / 删除\n"
        "• `/setrecurringtime 09:00` — logging time / 记账时间"
    ),
    "guide_remind": (
        "⏰ *Reminders / 提醒*\n\n"
        "*Just say it / 直接说:*\n"
        "• `明天下午2点提醒我打电话给妈妈`\n"
        "• `every weekday at 9am remind me to stretch`\n"
        "• `每个月5号提醒我交房租`\n"
        "• `2027年1月9号交保险，提前14天和3天提醒我`\n\n"
        "*Or use commands / 或用指令:*\n"
        "• `/remind 2026-12-20 09:30 pay rent` — once / 一次\n"
        "• `/addweekly 09:00 mon team meeting` — weekly / 每周\n"
        "• `/addmonthly 5 09:00 before=3,0 pay rent` — monthly / 每月\n"
        "• `/reminders` — list / 查看\n"
        "• `/delreminder 2` — delete by number / 按编号删除\n\n"
        "Press Save on the preview, or nothing is saved.\n"
        "预览后要按 Save 才会保存。\n\n"
        "🌕 You get a reminder before lunar 初一 and 十五 automatically.\n"
        "农历初一、十五会自动提醒。\n"
        "Make your own lunar reminders on the website. / 自己设农历提醒请用网站。"
    ),
    "guide_wa": (
        "📱 *WhatsApp Reminders / WhatsApp 提醒*\n"
        "_Admin only / 仅管理员_\n\n"
        "*1. Connect / 连接:* `/linkwhatsapp`\n\n"
        "*2. Save people and groups / 保存联系人和群:*\n"
        "• `/addcontact Mom +60123456789`\n"
        "• `/contacts` · `/delcontact Mom`\n"
        "• `/groups`, then `/addgroup 2 家人群`\n\n"
        "*3. Remind / 设提醒:*\n"
        "• `用WhatsApp提醒家人群，明天早上9点交报告`\n"
        "• `/remindwa Mom 2026-12-20 09:30 happy birthday`\n"
        "• `/addweeklywa Mom 09:30 mon take medicine`\n"
        "• `/addmonthlywa Mom 15 09:00 before=3,0 pay insurance`\n\n"
        "For days-before on a one-off date, say it as a sentence.\n"
        "一次性提醒要提前几天，请用一句话说。"
    ),
    "guide_web": (
        "🌐 *Website / 网站*\n\n"
        "• `/weblogin` — one-time sign-in link / 一次性登录链接\n"
        "• `/weblogout` — sign out everywhere / 退出所有登录\n\n"
        "On the website: charts, edit any day, reminders, contacts, CSV import and export.\n"
        "网站上可以看图表、改任何一天的账、管理提醒和联系人、导入导出 CSV。"
    ),
}


def guide_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 Logging / 记录开销", callback_data="guide_log")],
        [InlineKeyboardButton("📅 Date Flexibility / 日期", callback_data="guide_date")],
        [InlineKeyboardButton("📦 Multiple Expenses / 多项开销", callback_data="guide_multi")],
        [InlineKeyboardButton("🧾 Other Expenses / 其他开销", callback_data="guide_other")],
        [InlineKeyboardButton("🔍 Querying / 查询", callback_data="guide_query")],
        [InlineKeyboardButton("✏️ Editing / 修改", callback_data="guide_edit")],
        [InlineKeyboardButton("🗑️ Deleting / 删除", callback_data="guide_delete")],
        [InlineKeyboardButton("🔁 Monthly Bills / 固定开销", callback_data="guide_bills")],
        [InlineKeyboardButton("⏰ Reminders / 提醒", callback_data="guide_remind")],
        [InlineKeyboardButton("📱 WhatsApp", callback_data="guide_wa")],
        [InlineKeyboardButton("🌐 Website / 网站", callback_data="guide_web")],
    ])


def back_to_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Back to Menu / 返回菜单", callback_data="guide_menu")]
    ])


@approved_only
async def guide(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        GUIDE_MENU_TEXT,
        parse_mode="Markdown",
        reply_markup=guide_menu_keyboard()
    )
