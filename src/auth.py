from telegram import Update
from . import config

def check_auth(update: Update, skip_topic_events: bool = False) -> bool:
    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
        return False
    if skip_topic_events and update.message and update.message.forum_topic_created:
        return False
    return True
