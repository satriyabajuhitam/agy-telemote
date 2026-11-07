from telegram import Update
from . import config

def check_auth(update: Update | None, skip_topic_events: bool = False) -> bool:
    if update is None:
        return False
    user = getattr(update, "effective_user", None)
    if not user or not hasattr(user, "id") or not config.is_user_allowed(user.id):
        return False
    if skip_topic_events and getattr(update, "message", None) and getattr(update.message, "forum_topic_created", None):
        return False
    return True
