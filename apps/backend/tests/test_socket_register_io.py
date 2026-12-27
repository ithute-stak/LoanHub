import asyncio
from datetime import datetime, timezone
from threading import get_ident
from unittest.mock import MagicMock, patch
from uuid import uuid4

from routers import ws


def test_socket_releases_auth_connection_before_listening():
    db = MagicMock()
    result = db.query.return_value.options.return_value.filter.return_value.first.return_value
    assert ws._load_socket_user(db, uuid4()) is result
    db.close.assert_called_once()


def test_presence_db_work_off_loop_and_stale_disconnect_suppressed():
    loop_thread = get_ident()
    def record(*args):
        assert get_ident() != loop_thread
        return [uuid4()]
    with patch.object(ws, "_record_presence", side_effect=record) as work, \
            patch.object(ws.manager, "is_user_online", return_value=True), \
            patch.object(ws.manager, "send_to_user") as send:
        asyncio.run(ws._broadcast_presence(uuid4(), False, datetime.now(timezone.utc)))
        work.assert_called_once()
        send.assert_not_called()


def test_typing_still_requires_membership():
    with patch.object(ws, "SessionLocal") as factory:
        db = factory.return_value.__enter__.return_value
        db.query.return_value.filter.return_value.first.return_value = None
        assert ws._typing_recipients(uuid4(), uuid4()) == []
        db.query.assert_called_once()
        factory.return_value.__exit__.assert_called_once()
