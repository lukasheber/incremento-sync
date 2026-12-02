"""The sync dialog in real Qt (offscreen), driven by a fake controller."""
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[1]

SCRIPT_HEAD = dedent(r"""
    import os, sys, time
    from types import SimpleNamespace as NS
    sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "incremento_sync", "engine"),
                    os.path.join(os.environ["INCREMENTO_DIR"], "backend")]
    from aqt.qt import QApplication, Qt
    app = QApplication([])
    from incremento_sync import sync_dialog
    from sync_service import Conflict, SyncStatus

    NOW = time.time()
    PHONE = "phone:C:/Profile/sync/phone-hub"

    def phone(name="pixel", seen=None, changed=None):
        return NS(name=name, seen=seen, changed=changed)

    def status(folder=None, last_sync=None, published=None, conflicts=0, waiting=0, files=0, stale=0):
        return SyncStatus(folder is not None, folder, last_sync, conflicts, waiting, files, 0, stale,
                          last_published=published)

    class Controller:
        def __init__(self, folder=None, conflicts=(), last_sync=None, published=None, waiting_for_anki=0, stale=0,
                     phones=(), code=None, running=True, unavailable=None, syncing=False, error=None):
            self.folder, self._conflicts = folder, list(conflicts)
            self.last_sync, self.published, self.waiting_for_anki, self.stale = last_sync, published, waiting_for_anki, stale
            self.phones, self.code, self.running, self.unavailable = list(phones), code, running, unavailable
            self.syncing, self.error = syncing, error
            self.calls, self.done = [], None
        def status(self):
            return status(self.folder, self.last_sync, self.published, len(self._conflicts), self.waiting_for_anki,
                          0, self.stale)
        def conflicts(self):
            return list(self._conflicts)
        def activity(self):
            return NS(syncing=self.syncing, error=self.error)
        def phone_unavailable(self):
            return self.unavailable
        def phone(self):
            return NS(running=self.running, code=self.code, seconds_left=272, address="192.168.1.20",
                      phones=list(self.phones))
        def start_phone(self):
            self.calls.append(("start_phone",))
            self.folder, self.code = PHONE, "123 456"
        def new_code(self):
            self.calls.append(("new_code",))
            self.code = "999 000"
        def cancel_code(self):
            self.calls.append(("cancel_code",))
            self.code = None
        def remove_phone(self, name):
            self.calls.append(("remove_phone", name))
            self.phones = [p for p in self.phones if p.name != name]
        def configure(self, folder):
            self.calls.append(("configure", folder))
            if folder == "bad":
                raise RuntimeError("holds several libraries")
            self.folder = folder
        def configure_hub(self, code):
            self.calls.append(("configure_hub", code))
            if code == "bad":
                raise RuntimeError("The hub cannot be used: refused")
            self.folder = "hub:desktop:0a1b2c3d"
        def disable(self):
            self.calls.append(("disable",))
            self.folder = None
        def sync(self, done):
            self.calls.append(("sync",))
            self.done = done
        def discard_stale(self):
            self.calls.append(("discard_stale",))
            self.waiting_for_anki, self.stale = 0, 0
        def resolve(self, conflict_id, value):
            self.calls.append(("resolve", conflict_id, value))
            self._conflicts = [c for c in self._conflicts if c.id != conflict_id]

    def shown(widget):
        return not widget.isHidden()
""")


def _run(body: str) -> None:
    result = subprocess.run([sys.executable, "-c", SCRIPT_HEAD + dedent(body)], cwd=ROOT,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


# --- What the status says ---------------------------------------------------------------------------------------

def test_a_phone_that_synced_after_this_computer_sent_its_changes_is_up_to_date():
    _run(r"""
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 60, published=NOW - 600),
                                         phones=[phone(seen=NOW - 120, changed=NOW - 300)], now=NOW)
        assert lines == [("ok", "Everything is up to date."),
                         ("ok", "pixel synced 2 min ago and has all of this computer's changes.")]
    """)


def test_a_phone_that_synced_before_the_newest_changes_gets_them_at_its_next_sync():
    _run(r"""
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 10, published=NOW - 10),
                                         phones=[phone(seen=NOW - 3000)], now=NOW)
        assert lines == [("info", "pixel synced 50 min ago. It gets this computer's newest changes the next time it syncs.")]
    """)


def test_a_phone_that_cannot_take_some_changes_is_not_told_they_follow_at_its_next_sync():
    # meenotek's phone refused two batches at every sync, while the window said the changes would follow.
    _run(r"""
        stuck = NS(name="pixel", seen=NOW - 300, changed=None, behind=30501, files_waiting=0)
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 10, published=NOW - 10),
                                         phones=[stuck], blocked=True, now=NOW)
        assert lines == [("info", "pixel was last in touch 5 min ago. Some of this computer's changes can't "
                                  "reach it: the message in red says why.")]
    """)


def test_changes_a_phone_sent_after_the_last_sync_here_are_on_their_way():
    _run(r"""
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 600, published=NOW - 900),
                                         phones=[phone(seen=NOW - 30, changed=NOW - 30)], now=NOW)
        assert ("busy", "Taking in your phone's newest changes…") in lines
        assert ("ok", "Everything is up to date.") not in lines
        running = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 600), phones=[phone(seen=NOW)],
                                           activity=NS(syncing=True, error=None), now=NOW)
        assert ("busy", "Sending and receiving changes…") in running
    """)


def test_a_new_phone_is_paired_and_waits_for_its_first_sync():
    _run(r"""
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW, published=NOW), phones=[phone()], now=NOW)
        assert lines == [("info", "pixel is paired. It sends and receives at its first sync.")]
    """)


def test_waiting_for_anki_web_conflicts_and_failures_are_said_plainly():
    _run(r"""
        lines = sync_dialog.status_lines(
            "phone", status(PHONE, last_sync=NOW, published=NOW - 60, conflicts=1, waiting=3),
            phones=[phone(seen=NOW)], activity=NS(syncing=False, error="disk full"), now=NOW)
        kinds = [kind for kind, _ in lines]
        assert kinds == ["ok", "wait", "warn", "error"]
        assert lines[1][1].startswith("3 changes from another device are waiting for their cards")
        assert "AnkiWeb" in lines[1][1]
        assert lines[2][1] == "1 change needs your decision (below)."
        assert lines[3][1] == "The last sync did not finish: disk full"
        one = sync_dialog.status_lines("folder", status("C:/Cloud", last_sync=NOW, waiting=1), now=NOW)
        assert one[1][1].startswith("1 change from another device is waiting for its card")
    """)


def test_a_folder_says_when_it_last_synced():
    _run(r"""
        assert sync_dialog.status_lines("folder", status("C:/Cloud", last_sync=NOW - 900), now=NOW) == [
            ("ok", "Synced 15 min ago.")]
        assert sync_dialog.status_lines("folder", status("C:/Cloud"), now=NOW) == [("info", "Not synced yet.")]
        assert sync_dialog.ago(NOW - 5, NOW) == "just now"
    """)


# --- Setting up -------------------------------------------------------------------------------------------------

def test_an_unconfigured_profile_offers_the_phone_first_then_a_cloud_folder_then_another_computer():
    _run(r"""
        dialog = sync_dialog.SyncDialog("Main", Controller())
        assert shown(dialog._setup) and not shown(dialog._pairing_page) and not shown(dialog._status_page)
        assert dialog._phone_setup.text() == "Set up phone sync" and dialog._phone_setup.isEnabled()
        assert dialog._phone_setup.isDefault()
        assert dialog._choose.text() == "Choose folder…" and dialog._choose.isEnabled()
        assert dialog._hub.text().startswith("Advanced") and dialog._hub.isFlat()
        assert not shown(dialog._sync) and not shown(dialog._phone_unavailable)
    """)


def test_phone_sync_says_why_it_cannot_be_set_up():
    _run(r"""
        dialog = sync_dialog.SyncDialog("Main", Controller(unavailable="needs Python 3.13"))
        assert not dialog._phone_setup.isEnabled()
        assert "needs Python 3.13" in dialog._phone_unavailable.text() and shown(dialog._phone_unavailable)
        assert dialog._choose.isEnabled()
    """)


def test_a_phone_that_cannot_be_set_up_is_explained_and_nothing_changes():
    _run(r"""
        messages = []
        sync_dialog.showInfo = lambda text, **kwargs: messages.append(text)
        controller = Controller()
        def refuse():
            raise RuntimeError("port blocked")
        controller.start_phone = refuse
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog.use_phone()

        assert messages == ["Phone sync could not be set up: port blocked"] and shown(dialog._setup)
    """)


# --- Pairing ----------------------------------------------------------------------------------------------------

def test_setting_up_the_phone_shows_only_the_pairing_steps_and_the_code():
    _run(r"""
        controller = Controller()
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog._phone_setup.click()

        assert controller.calls == [("start_phone",)]
        assert shown(dialog._pairing_page) and not shown(dialog._setup) and not shown(dialog._status_page)
        assert dialog._code.text() == "123 456" and "4:32 left" in dialog._code_note.text()
        assert "123456,192.168.1.20" in dialog._address.text()
        assert not shown(dialog._new_code) and not shown(dialog._cancel_code)  # nothing to cancel to yet
        assert not shown(dialog._sync)
        assert dialog._ticker.isActive() and dialog._ticker.interval() == sync_dialog.CODE_TICK_MS
    """)


def test_once_the_phone_is_paired_the_code_goes_away_and_the_status_shows():
    _run(r"""
        controller = Controller(folder=PHONE, code="123 456")
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._pairing_page)

        controller.code, controller.phones = None, [phone()]  # the hub closes the code when a phone pairs
        dialog.refresh()

        assert not shown(dialog._pairing_page) and shown(dialog._status_page)
        assert dialog._mode_heading.text() == "Syncing with your phone"
        assert "pixel is paired" in dialog._status.text()
        assert shown(dialog._pair_another) and shown(dialog._remove) and not shown(dialog._change)
        assert shown(dialog._sync)  # a phone syncs by itself, and Sync now prepares changes for it at once
        assert "closing this window does not stop it" in dialog._how.text()
        assert dialog._ticker.interval() == sync_dialog.STATUS_TICK_MS
    """)


def test_an_expired_code_offers_a_new_one():
    _run(r"""
        controller = Controller(folder=PHONE)
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._pairing_page) and "expired" in dialog._code_note.text() and shown(dialog._new_code)

        dialog._new_code.click()

        assert controller.calls == [("new_code",)] and dialog._code.text() == "999 000"
    """)


def test_pairing_another_phone_can_be_cancelled_back_to_the_status():
    _run(r"""
        controller = Controller(folder=PHONE, phones=[phone(seen=NOW)], last_sync=NOW)
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._status_page)

        dialog._pair_another.click()
        assert shown(dialog._pairing_page) and dialog._code.text() == "999 000" and shown(dialog._cancel_code)
        dialog._cancel_code.click()

        assert controller.calls == [("new_code",), ("cancel_code",)] and shown(dialog._status_page)
    """)


def test_a_phone_server_that_is_not_running_says_so():
    _run(r"""
        dialog = sync_dialog.SyncDialog("Main", Controller(folder=PHONE, running=False))
        assert shown(dialog._status_page) and shown(dialog._error) and "not running" in dialog._error.text()
    """)


# --- Phones and stopping ----------------------------------------------------------------------------------------

def test_removing_the_only_phone_asks_first():
    _run(r"""
        answers = [False, True]
        sync_dialog.askUser = lambda text, **kwargs: answers.pop(0) if "pixel" in text else None
        controller = Controller(folder=PHONE, phones=[phone(seen=NOW)])
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog._remove.click()
        assert controller.calls == []
        dialog._remove.click()

        assert controller.calls == [("remove_phone", "pixel")]
        assert shown(dialog._pairing_page)  # no phone left: back to pairing
    """)


def test_with_several_phones_removing_asks_which():
    _run(r"""
        sync_dialog.askUser = lambda text, **kwargs: True
        sync_dialog.QInputDialog.getItem = staticmethod(lambda *args: ("tablet", True))
        controller = Controller(folder=PHONE, phones=[phone(seen=NOW), phone("tablet", seen=NOW)])
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog._remove.click()

        assert controller.calls == [("remove_phone", "tablet")]
    """)


def test_stopping_phone_sync_asks_first_and_goes_back_to_the_choices():
    _run(r"""
        answers = [False, True]
        sync_dialog.askUser = lambda text, **kwargs: answers.pop(0)
        controller = Controller(folder=PHONE, phones=[phone(seen=NOW)])
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert dialog._stop.text() == "Stop phone sync"

        dialog._stop.click()
        assert controller.calls == [] and shown(dialog._status_page)
        dialog._stop.click()

        assert controller.calls == [("disable",)]
        assert shown(dialog._setup) and not shown(dialog._status_page) and not dialog._ticker.isActive()
    """)


# --- A cloud folder or another computer ----------------------------------------------------------------------------

def test_a_cloud_folder_profile_shows_its_folder_and_sync_now():
    _run(r"""
        dialog = sync_dialog.SyncDialog("Main", Controller(folder="C:/Cloud", last_sync=NOW - 60))
        assert dialog._mode_heading.text() == "Syncing through a cloud folder"
        assert dialog._where.text() == "C:/Cloud" and shown(dialog._change) and shown(dialog._sync)
        assert not shown(dialog._pair_another) and not shown(dialog._remove) and not shown(dialog._conflicts_box)
        assert dialog._stop.text() == "Stop syncing" and "15 minutes" in dialog._how.text()
    """)


def test_sync_now_shows_progress_and_refreshes_when_done():
    _run(r"""
        controller = Controller(folder="C:/Cloud")
        dialog = sync_dialog.SyncDialog("Main", controller)
        dialog._sync.click()
        assert controller.calls == [("sync",)]
        assert dialog._sync.text() == "Syncing…" and not dialog._sync.isEnabled()
        assert not dialog._stop.isEnabled() and not dialog._change.isEnabled()

        controller.done()

        assert dialog._sync.text() == "Sync now" and dialog._sync.isEnabled()
    """)


def test_a_folder_the_service_refuses_is_explained_and_changes_nothing():
    _run(r"""
        messages = []
        sync_dialog.showInfo = lambda text, **kwargs: messages.append(text)
        controller = Controller()
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog.use_folder("bad")

        assert messages == ["This folder can't be used: holds several libraries"] and shown(dialog._setup)
        dialog.use_folder("C:/Cloud")
        assert dialog._where.text() == "C:/Cloud" and dialog._sync.isEnabled()
    """)


def test_a_hub_is_paired_with_a_code_and_shown_by_the_device_it_was_paired_as():
    _run(r"""
        messages = []
        sync_dialog.showInfo = lambda text, **kwargs: messages.append(text)
        controller = Controller()
        dialog = sync_dialog.SyncDialog("Main", controller)

        dialog.use_hub("bad")

        assert messages == ["This folder can't be used: The hub cannot be used: refused"] and shown(dialog._setup)
        dialog.use_hub("  ihub1-code  ")
        assert controller.calls[-1] == ("configure_hub", "ihub1-code")
        assert dialog._mode_heading.text() == "Syncing through another computer"
        assert "desktop" in dialog._where.text() and "0a1b2c3d" not in dialog._where.text()
    """)


# --- Conflicts and waiting changes -------------------------------------------------------------------------------

def test_a_conflict_reads_as_this_computer_against_the_other_device_and_can_be_settled():
    _run(r"""
        conflict = Conflict(4, "priority", "card:7", ["h1", "h2"], [{"priority": 30.0}, {"priority": 90.0}], 1)
        controller = Controller(folder=PHONE, phones=[phone(seen=NOW)], conflicts=[conflict])
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._conflicts_box) and "1 change needs your decision" in dialog._status.text()
        assert dialog._list.item(0).text() == "Priority of card 7: this computer 90 · other device 30"
        assert not dialog._use_theirs.isEnabled()

        dialog._list.setCurrentRow(0)
        assert dialog._use_theirs.isEnabled()
        dialog._use_theirs.click()

        assert controller.calls == [("resolve", 4, {"priority": 30.0})]
        assert dialog._list.count() == 0 and not shown(dialog._conflicts_box)
    """)


def test_values_are_described_briefly_and_deletions_are_named():
    _run(r"""
        assert sync_dialog.describe_value("priority", {"priority": 12.5}) == "12.5"
        assert sync_dialog.describe_value("reading_position", {"page": 42, "scroll_ratio": 0.1,
                                                                "read_page": 41, "read_anchor_json": ""}) == "page 42"
        assert sync_dialog.describe_value("pdf_highlight", None) == "deleted"
        long = sync_dialog.describe_value("reader_bookmark", {"comment_text": "x" * 200})
        assert len(long) == sync_dialog.MAX_VALUE_TEXT and long.endswith("…")
    """)


def test_changes_waiting_too_long_can_be_discarded_after_confirming():
    _run(r"""
        answers = [False, True]
        sync_dialog.askUser = lambda text, **kwargs: answers.pop(0) if "Discard 3" in text else None
        controller = Controller(folder="C:/Cloud", waiting_for_anki=3, stale=3)
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert "3 changes have waited over 30 days" in dialog._status.text() and shown(dialog._discard)

        dialog._discard.click()
        assert controller.calls == []
        dialog._discard.click()

        assert controller.calls == [("discard_stale",)]
        assert "30 days" not in dialog._status.text() and not shown(dialog._discard)
    """)


def test_the_discard_button_is_hidden_when_nothing_waited_too_long():
    _run(r"""
        dialog = sync_dialog.SyncDialog("Main", Controller(folder="C:/Cloud", waiting_for_anki=2))
        assert not shown(dialog._discard) and "waiting for their cards" in dialog._status.text()
    """)


# --- A long sync shows how far it is ----------------------------------------------------------------------------

def test_a_running_sync_says_which_files_it_is_at_instead_of_only_that_it_runs():
    _run(r"""
        progress = NS(stage="preparing", done=120, total=3400)
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 600), phones=[phone(seen=NOW)],
                                         activity=NS(syncing=True, error=None, progress=progress), now=NOW)
        assert ("busy", "Preparing files for sync: 120 of 3400…") in lines
        assert ("busy", "Sending and receiving changes…") not in lines
        sending = sync_dialog.status_lines("folder", status("C:/Cloud"), now=NOW,
                                           activity=NS(syncing=True, error=None, progress=NS(stage="sending", done=1, total=2)))
        assert ("busy", "Sending files: 1 of 2…") in sending
        receiving = sync_dialog.status_lines("folder", status("C:/Cloud"), now=NOW,
                                             activity=NS(syncing=True, error=None, progress=NS(stage="receiving", done=0, total=9)))
        assert ("busy", "Receiving files: 0 of 9…") in receiving
    """)


def test_files_left_for_a_later_sync_are_counted_with_their_size():
    _run(r"""
        left = SyncStatus(True, "C:/Cloud", NOW - 60, 0, 0, 0, 0, files_to_send=4, bytes_to_send=3 * 1024 ** 3,
                          files_to_receive=1)
        lines = sync_dialog.status_lines("folder", left, now=NOW)
        assert ("wait", "4 files are still to be sent (3.0 GB).") in lines
        assert ("wait", "1 file is still to be received.") in lines
        assert sync_dialog.size_text(512) == "512 B" and sync_dialog.size_text(1536 * 1024) == "1.5 MB"
    """)


def test_the_window_shows_a_progress_bar_while_files_move_and_follows_it_closely():
    _run(r"""
        class Busy(Controller):
            progress = None
            def activity(self):
                return NS(syncing=self.progress is not None, error=None, progress=self.progress)

        controller = Busy(folder="C:/Cloud", last_sync=NOW)
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert not shown(dialog._progress) and dialog._ticker.interval() == sync_dialog.STATUS_TICK_MS

        controller.progress = NS(stage="sending", done=30, total=120)
        dialog.refresh()
        assert shown(dialog._progress)
        assert (dialog._progress.value(), dialog._progress.maximum()) == (30, 120)
        assert dialog._ticker.interval() == sync_dialog.PROGRESS_TICK_MS
        assert "Sending files: 30 of 120" in dialog._status.text()

        controller.progress = None
        dialog.refresh()
        assert not shown(dialog._progress) and dialog._ticker.interval() == sync_dialog.STATUS_TICK_MS
    """)


def test_a_phone_still_fetching_documents_is_not_said_to_have_all_changes():
    _run(r"""
        fetching = NS(name="pixel", seen=NOW - 60, changed=None, behind=0, files_waiting=120)
        lines = sync_dialog.status_lines("phone", status(PHONE, last_sync=NOW - 30, published=NOW - 600),
                                         phones=[fetching], now=NOW)
        assert lines == [("busy", "pixel synced 1 min ago. 120 of this computer's documents are still on their way to it.")]
        one = NS(name="pixel", seen=NOW - 60, changed=None, behind=0, files_waiting=1)
        assert sync_dialog.status_lines("phone", status(PHONE, published=NOW - 600), phones=[one], now=NOW)[0][1] \
            == "pixel synced 1 min ago. 1 of this computer's documents is still on its way to it."
        placing = NS(name="pixel", seen=NOW - 60, changed=None, behind=4, files_waiting=0)
        assert sync_dialog.status_lines("phone", status(PHONE, published=NOW - 600), phones=[placing], now=NOW) == [
            ("info", "pixel synced 1 min ago. Some of this computer's changes are not in place there yet; "
                     "they follow at its next sync.")]
        complete = NS(name="pixel", seen=NOW - 60, changed=None, behind=0, files_waiting=0)
        assert ("ok", "pixel synced 1 min ago and has all of this computer's changes.") in sync_dialog.status_lines(
            "phone", status(PHONE, published=NOW - 600), phones=[complete], now=NOW)
    """)


def test_pairing_also_shows_the_tailscale_address_when_there_is_one():
    _run(r"""
        class WithTailscale(Controller):
            def phone(self):
                return NS(running=True, code=self.code, seconds_left=272, address="192.168.1.20",
                          tailscale="100.78.202.115", phones=list(self.phones))

        dialog = sync_dialog.SyncDialog("Main", WithTailscale(folder=PHONE, code="099 118"))
        text = dialog._address.text()
        assert "099118,192.168.1.20" in text and "Tailscale" in text and "099118,100.78.202.115" in text
        plain = sync_dialog.SyncDialog("Main", Controller(folder=PHONE, code="099 118"))
        assert "Tailscale" not in plain._address.text()
    """)


# --- What it found, and a report to save for help ------------------------------------------------------------------

def test_the_overview_says_how_many_are_on_the_phone_on_their_way_left_and_cannot_sync():
    _run(r"""
        from sync_service import Delivery, Inventory
        found = Inventory(found=47, ready=40, preparing=3, missing=3, too_big=1,
                          left_out=(("missing", "a.pdf"), ("missing", "b.pdf"), ("missing", "c.pdf"),
                                    ("too_big", "huge.pdf")),
                          deliveries=(("Pixel", Delivery(have=30, fetching=6, waiting=4)),))
        view = sync_dialog.overview(found, target="Pixel")
        assert view.headline == "30 of 43 documents and files are on Pixel · 13 left", view.headline
        assert view.percent == 69
        tiles = {tile.key: (tile.count, tile.label) for tile in view.tiles}
        assert tiles == {"have": (30, "On Pixel"), "fetching": (6, "Downloading to Pixel"),
                         "waiting": (4, "Waiting for Pixel"), "preparing": (3, "Preparing on this computer"),
                         "cannot": (4, "Can't sync")}, tiles
        assert [count for _, count in view.segments] == [30, 6, 4, 3, 4]
        assert view.left_out == ["Not on this computer: a.pdf, b.pdf, c.pdf", "Over 512 MB: huge.pdf"], view.left_out

        done = sync_dialog.overview(Inventory(found=5, ready=5, deliveries=(("Pixel", Delivery(5, 0, 0)),)), target="Pixel")
        assert done.headline == "All 5 documents and files are on Pixel" and done.percent == 100 and done.complete

        # A phone that has not said what it has: what is ready here, and why the rest is not known.
        unknown = sync_dialog.overview(Inventory(found=10, ready=7, preparing=3), target="Pixel")
        assert unknown.headline == "7 of 10 documents and files are ready to sync", unknown.headline
        assert [tile.key for tile in unknown.tiles] == ["ready", "preparing", "cannot"]
        assert "Pixel has not said yet which ones it has" in unknown.note

        assert sync_dialog.overview(None, counting=True).headline == "Counting documents and files…"
        assert sync_dialog.overview(Inventory()).headline == "No PDFs, EPUBs, local files or videos found in this collection"
    """)


def test_the_window_shows_the_overview_counts_when_it_opens_and_again_after_a_sync():
    _run(r"""
        from sync_service import Delivery, Inventory

        class Counting(Controller):
            asked = []
            def inventory(self, done):
                self.asked.append(done)

        controller = Counting(folder=PHONE, phones=[phone(seen=NOW)], last_sync=NOW, published=NOW - 60)
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert len(controller.asked) == 1 and dialog._headline.text() == "Counting documents and files…"
        dialog.refresh()
        assert len(controller.asked) == 1  # one count at a time

        controller.asked[0](Inventory(found=7, ready=5, preparing=2, deliveries=(("pixel", Delivery(3, 1, 1)),)))
        assert dialog._headline.text() == "3 of 7 documents and files are on pixel · 4 left"
        assert dialog._tiles["have"].count() == "3" and dialog._tiles["fetching"].count() == "1"
        assert dialog._tiles["preparing"].count() == "2" and shown(dialog._bar)
        assert "pixel synced" in dialog._status.text()  # the details stay below

        dialog._sync.click()
        controller.done()
        assert len(controller.asked) == 2  # a sync changes how far they are

        controller.asked[1](None)  # counting failed: the last counts stay and nothing is said to be wrong
        assert dialog._headline.text() == "3 of 7 documents and files are on pixel · 4 left"
    """)


def test_an_error_shows_as_a_banner_above_everything():
    _run(r"""
        controller = Controller(folder="C:/Cloud", last_sync=NOW, error="disk full")
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._error) and "disk full" in dialog._error.text()
        controller.error = None
        dialog.refresh()
        assert not shown(dialog._error)
    """)


def test_save_log_writes_the_report_where_the_user_chooses_and_says_where():
    _run(r"""
        said = []
        sync_dialog.showInfo = lambda text, **kw: said.append(("info", text))
        sync_dialog.showWarning = lambda text, **kw: said.append(("warning", text))
        sync_dialog.QFileDialog.getSaveFileName = staticmethod(lambda *a, **kw: ("C:/Users/me/report.txt", ""))

        class Saving(Controller):
            def save_log(self, path, done):
                self.calls.append(("save_log", path))
                done(None if path.endswith(".txt") else "disk full")

        controller = Saving()  # nothing set up yet: the report still helps
        dialog = sync_dialog.SyncDialog("Main", controller)
        assert shown(dialog._save_log) and dialog._save_log.isFlat()
        dialog._save_log.click()
        assert controller.calls == [("save_log", "C:/Users/me/report.txt")]
        assert said[-1][0] == "info" and "C:/Users/me/report.txt" in said[-1][1]

        sync_dialog.QFileDialog.getSaveFileName = staticmethod(lambda *a, **kw: ("C:/full/report.log", ""))
        dialog._save_log.click()
        assert said[-1][0] == "warning" and "disk full" in said[-1][1]

        sync_dialog.QFileDialog.getSaveFileName = staticmethod(lambda *a, **kw: ("", ""))  # cancelled
        dialog._save_log.click()
        assert len(controller.calls) == 2
    """)


def test_lines_that_arrive_after_the_window_opened_are_not_cut_off():
    _run(r"""
        from sync_service import Inventory

        class Counting(Controller):
            asked = []
            def inventory(self, done):
                self.asked.append(done)

        controller = Counting(folder=PHONE, phones=[phone(seen=NOW)], last_sync=NOW, published=NOW - 60)
        dialog = sync_dialog.SyncDialog("Main", controller)
        dialog.show()
        app.processEvents()
        controller.asked[0](Inventory(found=9, ready=4, preparing=2, missing=2, too_big=1,
                                      left_out=(("missing", "a.pdf"), ("missing", "b.pdf"), ("too_big", "c.pdf"))))
        for _ in range(5):
            app.processEvents()
        label = dialog._left_out
        assert "Not on this computer" in label.text()
        assert label.height() >= label.heightForWidth(label.width()), (label.height(), label.heightForWidth(label.width()))
        grown = dialog.height()

        dialog._inventory = Inventory(found=2, ready=2)  # the files are back: the window gives the room back
        dialog.refresh()
        for _ in range(5):
            app.processEvents()
        assert dialog.height() < grown, (dialog.height(), grown)
    """)


def test_a_phone_that_syncs_is_counted_again_at_once_and_nothing_left_is_called_up_to_date():
    _run(r"""
        from sync_service import Delivery, Inventory

        class Counting(Controller):
            asked = []
            def inventory(self, done):
                self.asked.append(done)

        controller = Counting(folder=PHONE, phones=[phone(seen=NOW - 600)], last_sync=NOW, published=NOW - 900)
        dialog = sync_dialog.SyncDialog("Main", controller)
        controller.asked[0](Inventory(found=5, ready=5, deliveries=(("pixel", Delivery(4, 0, 1)),)))
        # The phone has everything sent before it last synced, but one file is still left: not "up to date".
        assert "Everything is up to date" not in dialog._status.text()

        controller.phones = [phone(seen=NOW)]  # the phone just synced
        dialog.refresh()
        assert len(controller.asked) == 2
        controller.asked[1](Inventory(found=5, ready=5, deliveries=(("pixel", Delivery(5, 0, 0)),)))
        assert "Everything is up to date" in dialog._status.text()
        dialog.refresh()
        assert len(controller.asked) == 2  # nothing new: no count
    """)


def test_why_another_device_is_not_syncing_is_said_from_the_note_it_left():
    _run(r"""
        from sync_health import Health
        from sync_service import Delivery, Inventory

        failed = Health(at=1, error="OSError: [Errno 28] No space left on device")
        skipped = Health(at=1, skipped=2, problems=("abc/000001-000000000001-ff.pack: size exceeds 8388608 bytes",))
        low = Health(at=1, free_bytes=100 * 1024 * 1024, incomplete=1)
        lines = sync_dialog.health_lines(Inventory(found=1, health=(("Pixel", failed), ("Tab", skipped), ("Old", low)),
                                                   oversized=1))
        assert lines == [
            ("error", "A batch of changes this computer published is too big for other devices to take in."),
            ("error", "Pixel could not finish its last sync: OSError: [Errno 28] No space left on device"),
            ("error", "Tab can't take in changes from this computer: it skipped 2 batches of them "
                      "(abc/000001-000000000001-ff.pack: size exceeds 8388608 bytes). Everything after them waits."),
            ("warn", "Old is waiting for a batch of changes that doesn't match its name yet. If this lasts, use Save log… "
                     "and send it to us."),
            ("warn", "Old has only 100.0 MB of storage left: documents may not fit."),
        ], lines
        # Through a folder, the other device has no name.
        assert sync_dialog.health_lines(Inventory(health=(("", failed),)))[0][1].startswith("the other device could not")
        assert sync_dialog.health_lines(Inventory(health=(("Pixel", Health(at=1)),))) == []
        assert sync_dialog.health_lines(None) == []
    """)


def test_a_phone_that_cannot_sync_shows_why_in_the_banner_and_is_not_called_up_to_date():
    _run(r"""
        from sync_health import Health
        from sync_service import Delivery, Inventory

        class Counting(Controller):
            asked = []
            def inventory(self, done):
                self.asked.append(done)

        controller = Counting(folder=PHONE, phones=[phone(seen=NOW)], last_sync=NOW, published=NOW - 60)
        dialog = sync_dialog.SyncDialog("Main", controller)
        controller.asked[0](Inventory(found=2, ready=2, deliveries=(("pixel", Delivery(0, 0, 2)),),
                                      health=(("pixel", Health(at=1, error="OSError: disk full")),)))
        assert shown(dialog._error) and "pixel could not finish its last sync: OSError: disk full" in dialog._error.text()
        assert "up to date" not in dialog._status.text()
    """)
