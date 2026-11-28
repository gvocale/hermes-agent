"""Deleting a session and recovering API turns stay under SQLite's expression limit (#140090)."""
import asyncio
import sqlite3
import threading

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.session_api_turn import admit_api_turn, recover_api_turns
from gateway.session_ingress_media import _media_root
from tests.fixtures.storage_seed import seed_messages, seed_session


def _plant(count):
    """``count`` retained API images, digests ordered so the last sorts last."""
    root = _media_root()
    planted = []
    for index in range(count):
        digest = f'{index:064x}'
        directory = root / digest
        directory.mkdir(parents=True)
        path = directory / f'api_{digest[:32]}.png'
        path.write_bytes(b'img' + index.to_bytes(4, 'big'))
        planted.append((digest, path))
    return planted


def _mention(owner, digest, name):
    seed_session(owner.persistence, 'keeper', 'cli')
    seed_messages(owner.persistence, 'keeper', {'role': 'user', 'content': f'notes {digest}/{name}'})


def _remaining(planted):
    return [digest for digest, path in planted if path.exists()]


def _settle_text(api, owner, session_id):
    _, _, row = admit_api_turn(
        api, session_id=session_id, request_id='turn-' + session_id,
        user_message='hello', conversation_history=[])
    started = owner.persistence.admissions.claim(epoch=owner.epoch, session_id=row['target_session_id'])
    owner.persistence.admissions.settle(
        epoch=owner.epoch, admission_id=row['admission_id'],
        generation=started.generation, outcome='completed')
    return row


async def _delete(api, session_id):
    app = web.Application()
    app.router.add_delete('/api/sessions/{session_id}', api._handle_delete_session)
    async with TestClient(TestServer(app)) as client:
        deleted = await client.delete('/api/sessions/' + session_id)
        return deleted.status, await deleted.text()


# A locked store raises ``OperationalError``; a corrupt one raises its parent ``DatabaseError``.
_STORE_ERRORS = [sqlite3.OperationalError('database is locked'),
                 sqlite3.DatabaseError('database disk image is malformed')]


def _exploding(error):
    def explode(conn, references, after_id=0):
        raise error
    return explode


@pytest.mark.asyncio
@pytest.mark.parametrize('count', [10, 1010])
async def test_delete_session_with_many_api_images_succeeds(api, owner, count):
    """The history scan's statement does not grow with the image count, so a thousand images
    do not 500 the delete, and only the image a transcript still names stays."""
    _settle_text(api, owner, 'chat')
    planted = _plant(count)
    kept_digest, kept_path = planted[-1]
    _mention(owner, kept_digest, kept_path.name)
    status, body = await _delete(api, 'chat')
    assert status == 200, body
    assert owner.persistence.sessions.get('chat') is None
    assert _remaining(planted) == [kept_digest]


@pytest.mark.asyncio
@pytest.mark.parametrize('error', _STORE_ERRORS, ids=type)
async def test_a_cleanup_failure_after_the_delete_committed_is_not_a_500(api, owner, monkeypatch, error):
    """The session is already gone when the image sweep runs: its failure is logged and the
    files stay for the next sweep, but the finished delete answers 200."""
    _settle_text(api, owner, 'chat')
    planted = _plant(1)
    monkeypatch.setattr('persistence.sqlite.authority._admission_media._history_mentions', _exploding(error))
    status, body = await _delete(api, 'chat')
    assert status == 200, body
    assert owner.persistence.sessions.get('chat') is None
    assert _remaining(planted) == [planted[0][0]]


@pytest.mark.asyncio
async def test_startup_recovery_survives_a_thousand_api_images(api, owner, monkeypatch):
    """Image collection at startup must not abort recovery of a queued API turn."""
    _, _, row = admit_api_turn(
        api, session_id='queued', request_id='queued-turn',
        user_message='pending', conversation_history=[])
    assert row['status'] == 'queued'
    planted = _plant(1010)
    kept_digest, kept_path = planted[-1]
    _mention(owner, kept_digest, kept_path.name)
    scheduled = []
    monkeypatch.setattr(owner, '_schedule', lambda ref: scheduled.append(ref.session_id))
    await recover_api_turns(api)
    assert scheduled == ['queued']
    assert _remaining(planted) == [kept_digest]


@pytest.mark.asyncio
@pytest.mark.parametrize('error', _STORE_ERRORS, ids=type)
async def test_startup_recovery_continues_when_image_collection_fails(api, owner, monkeypatch, caplog, error):
    """A collection error is logged and skipped, never a reason to leave queued turns unscheduled."""
    admit_api_turn(
        api, session_id='queued', request_id='queued-turn',
        user_message='pending', conversation_history=[])
    _plant(1)
    monkeypatch.setattr('persistence.sqlite.authority._admission_media._history_mentions', _exploding(error))
    scheduled = []
    monkeypatch.setattr(owner, '_schedule', lambda ref: scheduled.append(ref.session_id))
    await recover_api_turns(api)
    assert scheduled == ['queued']
    assert 'API image collection failed' in caplog.text


@pytest.mark.asyncio
async def test_startup_attachment_scan_allows_health_requests(api, owner, monkeypatch):
    from persistence.sqlite.authority import _admission_media

    planted = _plant(2)
    kept_digest, kept_path = planted[-1]
    _mention(owner, kept_digest, kept_path.name)
    loop = asyncio.get_running_loop()
    scan_entered = asyncio.Event()
    release_scan = threading.Event()
    scan_released_by_test = []
    original_scan = _admission_media._history_mentions

    def held_scan(conn, references, after_id=0):
        loop.call_soon_threadsafe(scan_entered.set)
        scan_released_by_test.append(release_scan.wait(timeout=5))
        return original_scan(conn, references, after_id)

    monkeypatch.setattr(_admission_media, '_history_mentions', held_scan)
    app = web.Application()
    app.router.add_get('/health', api._handle_health)

    async with TestClient(TestServer(app)) as client:
        recovery = asyncio.create_task(recover_api_turns(api))
        try:
            await asyncio.wait_for(scan_entered.wait(), timeout=5)
            async with client.get('/health', timeout=3) as response:
                assert response.status == 200
            assert not recovery.done(), 'Health must respond before the scan finishes'
        finally:
            release_scan.set()
            await recovery

    assert scan_released_by_test[0], 'The scan timed out while blocking the gateway loop'
    assert _remaining(planted) == [kept_digest]
