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
        "• `what did I spend last Monday?`\n\n"
        "The bot will show a full breakdown with total.\n"
        "机器人会显示完整明细和总额。"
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
        "⏭️ Keep old / 保留原值"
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
