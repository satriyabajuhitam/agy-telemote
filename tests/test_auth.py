from unittest.mock import MagicMock
from telegram import Update, User, Message
from src import auth, config

def test_check_auth_allowed_user(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {1001})
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=1001)
    update.message = None
    assert auth.check_auth(update) is True

def test_check_auth_unauthorized_user(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {1001})
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=9999)
    update.message = None
    assert auth.check_auth(update) is False

def test_check_auth_no_user():
    update = MagicMock(spec=Update)
    update.effective_user = None
    assert auth.check_auth(update) is False

def test_check_auth_skip_topic_events(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ALLOWED_USERS", {1001})
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock(spec=User, id=1001)
    msg = MagicMock(spec=Message)
    msg.forum_topic_created = True
    update.message = msg
    assert auth.check_auth(update, skip_topic_events=True) is False
