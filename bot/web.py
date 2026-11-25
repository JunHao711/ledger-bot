"""/weblogin: the way into the website. The bot sends a one-time link (a few minutes, one use); opening it and pressing
"Log in" starts a session. /weblogout ends every session of the user. Nobody types a password anywhere."""
import asyncio

from telegram import LinkPreviewOptions

import config
from bot.common import approved_only
from core import web_auth

NOT_SET_UP = "⚠️ The website is not set up on this server yet.\n这台服务器还没有设置网站。"


@approved_only
async def web_login(update, context):
    if not config.WEB_BASE_URL:
        await update.message.reply_text(NOT_SET_UP)
        return
    token = await asyncio.to_thread(web_auth.create_login_link, update.effective_user.id)
    await update.message.reply_text(
        f"🔑 Your login link (works once, for {web_auth.LINK_MINUTES} minutes; do not share it):\n"
        f"{config.WEB_BASE_URL}/login/{token}\n\n"
        f"登录链接（只能用一次，{web_auth.LINK_MINUTES} 分钟内有效，请不要转发）。",
        link_preview_options=LinkPreviewOptions(is_disabled=True))       # nobody's server should fetch it for a preview


@approved_only
async def web_logout(update, context):
    count = await asyncio.to_thread(web_auth.delete_all_sessions, update.effective_user.id)
    await update.message.reply_text(f"✅ Logged out of the website everywhere ({count} browser(s)).\n已在所有浏览器退出网站。")
