"""Why a device is not syncing, said where someone can see it ("still doesn't sync the files").

A phone that cannot take in the computer's changes used to keep the reason in its own log: the computer showed only
that it was behind. Now every device leaves a short note of its last sync in its folder of the library (and a copy
beside its own sync data): when, what failed, which batches it skipped, how much storage it has left. The computer
reads the other devices' notes, and checks its own published batches against what receivers accept.
"""
import json
import sqlite3

import pytest

import db
import paths
import sync_exchange
import sync_health
import sync_service
from sync_store import MemoryStore

DOCUMENTS = 3


def _collection(cards):
    col = sqlite3.connect(":memory:", check_same_thread=False)
    col.execute("CREATE TABLE col (usn INTEGER, scm INTEGER, mod INTEGER DEFAULT 1)")
    col.execute("INSERT INTO col(usn, scm) VALUES (20, 1000)")
    col.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT)")
    col.execute("CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, usn INTEGER)")
    for card_id in cards:
        col.execute("INSERT INTO notes VALUES (?, ?)", (card_id * 10, f"g{card_id}"))
        col.execute("INSERT INTO cards VALUES (?, ?, 5)", (card_id, card_id * 10))
    return lambda sql, *args: col.execute(sql, args).fetchall()


CARDS = _collection(range(1, 30))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    db.close_connection()
    monkeypatch.setattr(sync_health, "_ABOUT", {})
    monkeypatch.setattr(sync_health, "_last_written", {})
    yield
    db.close_connection()


class Device:
    def __init__(self, tmp_path, name, store):
        self.addon, self.store = str(tmp_path / name), store
        sync_service.configure(self.addon, "P", f"store:{name}", query=CARDS, store=store)
        self.id = sync_service.sync_identity(db.get_connection(self.addon, "P")).device_id

    def add_documents(self, count, size=500):
        for index in range(1, count + 1):
            pdf = paths.get_pdf_dir(self.addon, "P") / f"book{index}.pdf"
            pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.write_bytes(b"%PDF-1.7\n" + f"book {index} ".encode() * size)
            with db.get_connection(self.addon, "P") as conn:
                conn.execute("INSERT INTO content_items(content_id, kind, card_id, note_id, storage_key, created_at, "
                             "updated_at) VALUES (?, 'pdf', ?, ?, ?, 1, 1)",
                             (f"{index:032x}", index, index * 10, f"pdfs/book{index}.pdf"))

    def sync(self):
        report = sync_service.sync_now(self.addon, "P", CARDS, store=self.store)
        while report.more:
            report = sync_service.sync_now(self.addon, "P", CARDS, store=self.store)
        return report

    def health_of_others(self):
        return dict(sync_service.inventory(self.addon, "P", CARDS, store=self.store).health)


def test_a_phone_whose_sync_fails_says_why_to_the_computer(tmp_path, monkeypatch):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.add_documents(DOCUMENTS)
    computer.sync()
    sync_health.set_about({"App": "Ankrimento test"})

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sync_service, "receive", full)
    with pytest.raises(OSError):
        phone.sync()
    monkeypatch.undo()

    health = computer.health_of_others()[phone.id]
    assert "No space left on device" in health.error
    assert health.about == {"App": "Ankrimento test"}
    assert [issue for issue, _ in sync_health.issues(health)] == ["failed"]
    # The phone can say it too, from its own copy, without reaching the computer.
    assert "No space left on device" in sync_health.read_local(phone.addon, "P").error


def test_a_batch_the_phone_skips_is_said_on_both_sides(tmp_path, monkeypatch):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.add_documents(DOCUMENTS)
    computer.sync()
    # Every receiver refuses a batch over this size; the computer published one bigger.
    monkeypatch.setattr(sync_exchange, "MAX_PACK_BYTES", 600)

    phone.sync()

    health = computer.health_of_others()[phone.id]
    issues = dict(sync_health.issues(health))
    assert issues["skipped"]["count"] == 1 and "size exceeds" in issues["skipped"]["why"]
    # The pack, and the snapshot part holding the same changes: both are over what receivers take.
    assert sync_service.inventory(computer.addon, "P", CARDS, store=store).oversized == 2
    report = sync_service.diagnostics(computer.addon, "P", CARDS, store=store)
    assert "Published batches other devices refuse (too big): 2" in report, report
    assert "  packs/" in report and "  snapshots/" in report


def test_a_phone_low_on_storage_is_said(tmp_path, monkeypatch):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.sync()
    monkeypatch.setattr(sync_health, "_free_bytes", lambda path: 120 * 1024 * 1024)

    phone.sync()

    health = computer.health_of_others()[phone.id]
    assert dict(sync_health.issues(health))["low_storage"] == {"free": 120 * 1024 * 1024}


def test_a_healthy_phone_has_nothing_to_say(tmp_path):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.add_documents(DOCUMENTS)
    computer.sync()

    phone.sync()

    health = computer.health_of_others()[phone.id]
    assert health.error is None and sync_health.issues(health) == []
    assert health.at > 0


def test_the_report_says_what_other_devices_report(tmp_path, monkeypatch):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.sync()
    sync_health.set_about({"App": "Ankrimento test"})
    monkeypatch.setattr(sync_service, "receive", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "disk full")))
    with pytest.raises(OSError):
        phone.sync()
    monkeypatch.undo()
    sync_health.set_about({})

    report = sync_service.diagnostics(computer.addon, "P", CARDS, store=store)

    assert "== What other devices report" in report
    assert f"{phone.id}: last sync failed" in report and "disk full" in report
    assert "App: Ankrimento test" in report


def test_an_unchanged_note_is_not_written_again_at_every_slice(tmp_path):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.sync()
    phone.sync()
    library = sync_service.sync_identity(db.get_connection(phone.addon, "P")).library_id
    rel = f"IncrementoSync/v1/{library}/devices/{phone.id}/{sync_health.HEALTH_FILE}"
    first = store.read(rel, 1 << 20)

    phone.sync()

    assert store.read(rel, 1 << 20) == first
    assert json.loads(first)["format"] == 1


def test_a_note_that_is_not_one_is_ignored(tmp_path):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.sync()
    phone.sync()
    library = sync_service.sync_identity(db.get_connection(phone.addon, "P")).library_id
    rel = f"IncrementoSync/v1/{library}/devices/{phone.id}/{sync_health.HEALTH_FILE}"
    for junk in (b"not json", b"[]", json.dumps({"format": 1, "at": "x", "problems": "x"}).encode()):
        store.write(rel, junk)
        assert phone.id not in computer.health_of_others()


def test_addresses_are_not_in_the_note_or_the_report(tmp_path, monkeypatch):
    store = MemoryStore()
    computer, phone = Device(tmp_path, "computer", store), Device(tmp_path, "phone", store)
    computer.sync()

    def unreachable(*args, **kwargs):
        raise ValueError("Can't reach the sync hub at 100.78.202.115:8765 (timed out); also [fe80::1]:8765, 192.168.1.5")

    monkeypatch.setattr(sync_service, "receive", unreachable)
    with pytest.raises(ValueError):
        phone.sync()
    monkeypatch.undo()

    note = computer.health_of_others()[phone.id].error
    report = sync_service.diagnostics(phone.addon, "P", CARDS, store=store)
    for text in (note, report, sync_health.read_local(phone.addon, "P").error):
        assert "100.78.202.115" not in text and "fe80::1" not in text and "192.168.1.5" not in text, text
    assert "Can't reach the sync hub at <address> (timed out)" in note
