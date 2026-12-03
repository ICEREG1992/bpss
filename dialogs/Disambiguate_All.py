import copy
import json
import os

from PyQt5.QtWidgets import (
    QWizard, QWizardPage, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
    QLineEdit, QFrame, QWidget, QMessageBox, QCheckBox, QTableWidgetItem
)
from PyQt5.QtCore import Qt, QThread, QTimer
from PyQt5.QtGui import QIcon, QBrush, QColor, QPainter

from Helpers import resource_path
from Workers import ResetWorker, WriteWorker
from widgets.LockedCell import LockedCellWidget
from widgets.Progress import ProgressWidget

STATE_DIR = "temp"
SETTINGS_FILE = "settings.json"

COL_NAMES = {1: "title", 2: "album", 3: "artist", 4: "stream"}


class _ElidedLabel(QLabel):
    """Single-line label that clips with an ellipsis instead of wrapping or widening its parent."""

    def __init__(self, text):
        super().__init__(text)
        self._full = text
        self.setToolTip(text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        painter = QPainter(self)
        elided = self.fontMetrics().elidedText(self._full, Qt.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft, elided)


class _StepPage(QWizardPage):
    """Thin wrapper so the page builders can stay plain widget functions."""

    def __init__(self, content, on_enter=None, validate=None, commit=False, next_id=None):
        super().__init__()
        self._on_enter = on_enter
        self._validate = validate
        self._next_id = next_id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(content)
        # A commit page shows the Commit button instead of Next, and the page
        # after it can't go Back to it. Used for the info page ("Run").
        self.setCommitPage(commit)

    def initializePage(self):
        # called whenever the page is entered going forward (and for the start page)
        if self._on_enter:
            self._on_enter()

    def validatePage(self):
        # called on Next / Commit / Finish; returning False keeps the user here
        return self._validate() if self._validate else True

    def nextId(self):
        # entry pages decide for themselves whether another round follows (-1 = Finish)
        if self._next_id is not None:
            return self._next_id()
        return super().nextId()


class DisambiguateAllDialog(QWizard):
    """
    Rounds:
      Info page (Run)
      Round 0:  running page -> entry page
      Round 1:  running page -> entry page      (only if some cells were "Unchanged")
      ...
    Every cell is written a pointer value per round. On the entry page you type what
    you saw in-game for each cell, or tick "Unchanged" if its text didn't change (we
    hit a pointer the game doesn't display, e.g. the stream name). Unchanged cells
    are retried with a different pointer in the next round; everything already
    identified is put back to its default text so only the unknowns are tested.
    """

    PAGE_INFO = 0

    @staticmethod
    def run_id(i):
        return 1 + 2 * i

    @staticmethod
    def entry_id(i):
        return 2 + 2 * i

    def __init__(self, ptrs_hash, synced_cells, table, defaults, parent=None):
        super().__init__(parent)
        self.ptrs_hash = ptrs_hash
        self.synced_cells = synced_cells
        self.table = table
        self.defaults = defaults
        self.ptrs_file = ptrs_hash + ".json"
        self.state_file = os.path.join(STATE_DIR, f"{ptrs_hash}_disambiguate.json")
        self.dirty = False

        # Cell state, shared by every round. Each entry:
        #   group, locked, row, key, col, col_name, title, original_value,
        #   assigned_pointer (this round's test pointer, or None),
        #   found (pointer the user saw, or None), gave_up, tried
        self.state = []
        self.dead = set()          # pointers written that didn't show up anywhere
        self.round_offset = 0      # absolute round number of rounds[0] (non-zero after a resume)
        # One dict per round in this session:
        #   state_before / dead_before: snapshot at the start of the round (what the game shows)
        #   signature: the entry-page inputs round i+1 was built from (None until it exists)
        #   rows: [(group, QLineEdit, QCheckBox)] for the entry page
        #   label: running-page QLabel
        self.rounds = []

        # Run / Next are asynchronous (workers on background threads), so
        # validatePage kicks them off and returns False. These flags let the
        # completion callbacks push the wizard forward.
        self._advance_ok = False
        self._finishing = False

        self.setWindowTitle("Disambiguate All")
        self.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        self.setFixedSize(500, 400)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        # Classic style: plain pages, Back button at the bottom (Aero puts it in the title bar)
        self.setWizardStyle(QWizard.ClassicStyle)

        # ---- Buttons ----
        self.setOption(QWizard.HaveCustomButton1, True)
        self.undo_btn = self.button(QWizard.CustomButton1)
        self.setButtonText(QWizard.CustomButton1, "Undo")
        self.setButtonText(QWizard.CommitButton, "Run")
        self.setButtonText(QWizard.CancelButton, "Close")
        self.setButtonLayout([
            QWizard.CustomButton1, QWizard.BackButton,
            QWizard.Stretch,
            QWizard.NextButton, QWizard.CommitButton, QWizard.FinishButton,
            QWizard.CancelButton,
        ])
        self.undo_btn.clicked.connect(self.do_undo)

        # ---- Pages ----
        # Info page is a commit page, so its button reads "Run" and Back is
        # never offered on the first running page (you can't un-run).
        self.setPage(self.PAGE_INFO, _StepPage(
            self._build_info_page(),
            on_enter=lambda: self._update_custom_buttons(self.PAGE_INFO),
            validate=self._validate_info_page,
            commit=True,
        ))

        # initializePage only fires going forward, so also react to Back navigation
        self.currentIdChanged.connect(self._update_custom_buttons)

        # ---- Resume ----
        if self._is_in_progress() and self._load_state():
            self.rounds = [self._new_round(self.state, self.dead)]
            self._create_round_pages(0)
            self._show_pointers_in_table(self.state)
            self.setStartId(self.run_id(0))
        self._update_custom_buttons(self.startId())

    # ------------------------------------------------------------------
    # Page builders
    # ------------------------------------------------------------------

    def _build_info_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setAlignment(Qt.AlignTop)

        body = QLabel(
            "This tool will help you disambiguate all cells at once.\n\n"
            "\t1. Click Run. This sets all synced cells to a unique pointer value and applies them to the game.\n"
            "\t2. Launch Burnout Paradise.\n"
            "\t3. Go to Settings > Audio Settings > EA Trax > Customize.\n"
            "\t4. Write down the order of the values.\n"
            "\t5. Once you're done, press Next and enter those values. "
            "Tick \"Unchanged\" for any cell whose text didn't change.\n"
            "\t6. Press Finish to lock in your changes. If any cells were unchanged, "
            "press Next instead to retry just those cells.\n\n"
            "To disambiguate locked cells with this tool, tick the box below. "
            "Don't preview any tracks while testing: a locked cell can share its pointer "
            "with the song's stream name, and the game crashes if it tries to stream a changed name."
        )
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(body)

        self.locked_checkbox = QCheckBox("Also disambiguate locked cells")
        layout.addWidget(self.locked_checkbox)

        layout.addStretch()
        return page

    def _build_running_page(self, i):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setAlignment(Qt.AlignTop)

        label = QLabel()
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(label)
        self.rounds[i]["label"] = label

        layout.addStretch()
        return page

    def _build_entry_page(self, i):
        """
        One block per cell written this round, in defaults.json song order:
            #. Song Title - Property: Default Value        [ ] Unchanged
            [ value seen in-game                                        ]
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # vertical scrolling only

        inner = QWidget()
        column = QVBoxLayout(inner)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(14)

        rows = []
        pending = self._pending(self.rounds[i]["state_before"])
        for n, e in enumerate(pending):
            default = self.defaults[e["key"]]["defaults"].get(e["col_name"], e["original_value"])
            title = e.get("title", e["key"])
            label = _ElidedLabel(f"{n + 1}. {title} - {e['col_name'].title()}: {default}")

            edit = QLineEdit()
            edit.setPlaceholderText("Pointer value")

            # Only locked cells can be "unchanged" (their pointer may be the stream name's).
            # A synced cell's pointer always shows up, so it gets no tickbox.
            unchanged = None
            if e.get("locked"):
                unchanged = QCheckBox("Unchanged")
                unchanged.toggled.connect(lambda checked, ed=edit, idx=i: self._on_unchanged_toggled(idx, ed, checked))

            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.addWidget(label, 1)
            if unchanged is not None:
                top.addWidget(unchanged, 0)

            block = QVBoxLayout()
            block.setContentsMargins(0, 0, 0, 0)
            block.setSpacing(4)
            block.addLayout(top)
            block.addWidget(edit)
            column.addLayout(block)
            rows.append((e["group"], edit, unchanged))

        column.addStretch()
        self.rounds[i]["rows"] = rows

        scroll.setWidget(inner)
        layout.addWidget(scroll)
        return page

    def _new_round(self, state, dead):
        return {
            "state_before": copy.deepcopy(state),
            "dead_before": set(dead),
            "signature": None,
            "rows": [],
            "label": None,
        }

    def _create_round_pages(self, i):
        self.setPage(self.run_id(i), _StepPage(
            self._build_running_page(i),
            on_enter=lambda i=i: self._refresh_running_page(i),
        ))
        self.setPage(self.entry_id(i), _StepPage(
            self._build_entry_page(i),
            on_enter=lambda i=i: self._enter_entry_page(i),
            validate=lambda i=i: self._validate_entry_page(i),
            next_id=lambda i=i: self.run_id(i + 1) if self._any_unchanged(i) else -1,
        ))

    def _truncate_rounds(self, keep):
        """Drop every round (and its pages) from index `keep` on."""
        while len(self.rounds) > keep:
            idx = len(self.rounds) - 1
            self.rounds.pop()
            for pid in (self.run_id(idx), self.entry_id(idx)):
                page = self.page(pid)
                if page is not None:
                    self.removePage(pid)
                    page.deleteLater()

    # ------------------------------------------------------------------
    # Page hooks
    # ------------------------------------------------------------------

    def _update_custom_buttons(self, page_id=None):
        """Undo / Back are the only ones we manage; QWizard handles the rest."""
        if page_id is None:
            page_id = self.currentId()
        self.undo_btn.setVisible(page_id != self.PAGE_INFO)
        # QWizard re-applies its own visibility for Back while switching pages,
        # so hide it one event-loop tick later. There's nothing to go back to on
        # the info page or on the first running page (you can't un-run).
        QTimer.singleShot(0, lambda: self.button(QWizard.BackButton).setVisible(
            self.currentId() not in (self.PAGE_INFO, self.run_id(0))))

    def _refresh_running_page(self, i):
        snapshot = self.rounds[i]["state_before"]
        pending = self._pending(snapshot)
        found = [e for e in snapshot if e.get("found") is not None]
        number = self.round_offset + i

        if number == 0:
            text = "All synced cells now have a unique pointer value.\n\n"
        else:
            text = (
                f"Round {number + 1}: the cells that didn't change are now using a different pointer. "
                "Everything already identified is back to its default text.\n\n"
            )
        text += (
            "\t1. Launch Burnout Paradise.\n"
            "\t2. Go to Settings > Audio Settings > EA Trax > Customize.\n"
            "\t3. Write down the value shown for each cell, then press Next.\n"
        )
        if any(e.get("locked") for e in pending):
            text += "\nDon't preview any tracks: locked cells may share a pointer with the stream name."
        text += f"\n\nCells being tested: {len(pending)}"
        if found:
            text += f"\nAlready identified: {len(found)}"
        self.rounds[i]["label"].setText(text)
        self._update_custom_buttons(self.run_id(i))

    def _enter_entry_page(self, i):
        self._update_custom_buttons(self.entry_id(i))
        # Next vs Finish depends on the Unchanged ticks, which may have survived a Back.
        # setFinalPage makes QWizard re-evaluate its buttons; do it once the page is current.
        QTimer.singleShot(0, lambda: self._sync_final_flag(i))

    def _any_unchanged(self, i):
        return any(chk is not None and chk.isChecked() for _, _, chk in self.rounds[i]["rows"])

    def _sync_final_flag(self, i):
        page = self.page(self.entry_id(i))
        if page is not None and self.rounds and i < len(self.rounds):
            page.setFinalPage(not self._any_unchanged(i))

    def _on_unchanged_toggled(self, i, edit, checked):
        edit.setEnabled(not checked)  # greyed out; the typed text is kept in case it's unticked
        self._sync_final_flag(i)

    def _validate_info_page(self):
        """The 'Run' (commit) button. Starts the async run; do_run advances when it's done."""
        if self._advance_ok:
            return True
        self.do_run()
        return False

    def _validate_entry_page(self, i):
        """Next / Finish on an entry page. Starts the async work; callbacks advance or close."""
        if self._advance_ok or self._finishing:
            return True
        self._submit_round(i)
        return False

    def _advance(self):
        self._advance_ok = True
        try:
            self.next()
        finally:
            self._advance_ok = False

    def _accept_now(self):
        self._finishing = True
        self.accept()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pending(state):
        """Cells written this round, in defaults.json song order (the table's row order)."""
        return sorted(
            (e for e in state if e.get("assigned_pointer") is not None),
            key=lambda e: (e["row"], e["col"]),
        )

    def _is_in_progress(self):
        try:
            with open(SETTINGS_FILE, "r") as f:
                settings = json.load(f)
            return self.ptrs_hash in settings.get("disambiguating", [])
        except Exception:
            return False

    def _set_in_progress(self, in_progress: bool):
        try:
            with open(SETTINGS_FILE, "r") as f:
                settings = json.load(f)
            disambiguating = settings.get("disambiguating", [])
            if in_progress:
                if self.ptrs_hash not in disambiguating:
                    disambiguating.append(self.ptrs_hash)
            else:
                disambiguating = [h for h in disambiguating if h != self.ptrs_hash]
            settings["disambiguating"] = disambiguating
            with open(SETTINGS_FILE, "w") as f:
                json.dump(settings, f, indent=4)
        except Exception as e:
            QMessageBox.warning(self, "Warning", f"Could not update settings:\n{e}")

    def _load_ptrs(self):
        with open(self.ptrs_file, "r") as f:
            return json.load(f)

    def _write_ptrs(self, ptrs):
        with open(self.ptrs_file, "w") as f:
            json.dump(ptrs, f, indent=2)

    def _load_state(self):
        try:
            with open(self.state_file, "r") as f:
                data = json.load(f)
            self.state = data["cells"]
            self.dead = set(data["dead"])
            self.round_offset = data["round"]
            return True
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read state file:\n{e}")
            self.state = []
            return False

    def _write_state(self, state, dead, round_number):
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(self.state_file, "w") as f:
            json.dump({"round": round_number, "dead": sorted(dead), "cells": state}, f, indent=2)

    def _delete_state(self):
        if os.path.isfile(self.state_file):
            os.remove(self.state_file)

    @staticmethod
    def _drop_override(ptrs, key, col_name):
        overrides = ptrs.get(key, {}).get("overrides")
        if overrides is None:
            return
        overrides.pop(col_name, None)
        if not overrides:
            del ptrs[key]["overrides"]

    def _apply_overrides(self, ptrs, state):
        """Found cells keep their pointer, cells under test use this round's pointer, the rest have none."""
        for e in state:
            pointer = e.get("found")
            if pointer is None:
                pointer = e.get("assigned_pointer")
            if pointer is None:
                self._drop_override(ptrs, e["key"], e["col_name"])
            else:
                ptrs[e["key"]].setdefault("overrides", {})[e["col_name"]] = pointer

    def _real_string(self, ptrs, key, col_name):
        """The string a cell actually refers to in the game; blank scans fall back to the default."""
        s = ptrs[key]["strings"].get(col_name, "")
        if s == "":
            s = self.defaults[key]["defaults"].get(col_name, "")
        return s

    def _pointer_options(self, ptrs, key, col_name):
        """Pointer list for a cell, borrowing from a row with the same string if needed."""
        options = ptrs[key].get("ptrs", {}).get(col_name, [])
        if len(options) <= 1:
            # FRICTION-style blank cells scan as "" with no pointers of their own;
            # the string they really share is the default one.
            s = self._real_string(ptrs, key, col_name)
            candidates = [
                a["ptrs"][col_name] for a in ptrs.values()
                if isinstance(a, dict)
                and "strings" in a and col_name in a["strings"]
                and a["strings"][col_name] == s
                and col_name in a.get("ptrs", {})
            ]
            options = next((o for o in candidates if len(o) > 1), options)
        return options

    def _test_soundtrack_path(self):
        return os.path.join(STATE_DIR, f"{self.ptrs_hash}_disambiguate.soundtrack")

    def _make_locked_cell_editable(self, row, col, text, original, pointer):
        """
        Same conversion BPSS.disambiguate_cell does for a locked cell: drop the
        LockedCellWidget and put in an editable item tagged as disambiguated.
        """
        item = QTableWidgetItem(QIcon(resource_path("media/star.png")), text)
        item.disambiguated = True
        item.prev_color = original  # BPSS.undisambiguate_cell reads this to rebuild the locked widget
        item.setToolTip(str(pointer))
        self.table.setCellWidget(row, col, None)
        self.table.setItem(row, col, item)

    def _show_cell(self, e, pointer):
        row, col = e["row"], e["col"]
        text = "{{{" + str(pointer) + "}}}"
        item = self.table.item(row, col)
        if item is not None and getattr(item, "disambiguated", False):
            # already converted by an earlier round
            item.setText(text)
            item.setToolTip(str(pointer))
        elif isinstance(self.table.cellWidget(row, col), LockedCellWidget):
            # locked cells become editable (disambiguated) cells
            self._make_locked_cell_editable(row, col, text, e["original_value"], pointer)
        else:
            # synced cell: becomes a disambiguated item, keeping its colour for undo
            prev = item.background() if item is not None else None
            new_item = QTableWidgetItem(QIcon(resource_path("media/star.png")), text)
            new_item.disambiguated = True
            new_item.prev_color = prev
            new_item.setToolTip(str(pointer))
            self.table.setItem(row, col, new_item)

    def _restore_cell(self, e):
        row, col = e["row"], e["col"]
        item = self.table.item(row, col)
        if e.get("locked"):
            if isinstance(self.table.cellWidget(row, col), LockedCellWidget):
                return  # never converted
            # put the locked widget back, like BPSS.undisambiguate_cell
            self.table.setItem(row, col, None)
            self.table.setCellWidget(row, col, LockedCellWidget(e["original_value"]))
        else:
            if item is not None and not getattr(item, "disambiguated", False):
                return  # never converted
            prev = getattr(item, "prev_color", None)
            new_item = QTableWidgetItem(e["original_value"])
            # after an app restart prev_color can be something other than a
            # brush (e.g. an int), which setBackground rejects
            if isinstance(prev, (QBrush, QColor)):
                new_item.setBackground(prev)
            self.table.setItem(row, col, new_item)

    def _show_pointers_in_table(self, state):
        """Mirror the {{{ptr}}} strings (found, or under test) into the main table."""
        self.table.blockSignals(True)  # avoid change-tracking and synced-cell propagation
        try:
            for e in state:
                if "row" not in e:
                    continue
                pointer = e.get("found")
                if pointer is None:
                    pointer = e.get("assigned_pointer")
                if pointer is None:
                    self._restore_cell(e)  # gave up on this one
                else:
                    self._show_cell(e, pointer)
        finally:
            self.table.blockSignals(False)

    def _restore_table_text(self, state):
        self.table.blockSignals(True)
        try:
            for e in state:
                if "row" in e:
                    self._restore_cell(e)
        finally:
            self.table.blockSignals(False)

    def _write_test_soundtrack(self, state):
        """
        Temp soundtrack for one round. Only the cells under test get a value, so
        everything already identified goes back to its default text.
        """
        blank = {"title": "", "album": "", "artist": "", "stream": ""}
        st = {}
        for e in self._pending(state):
            row = st.setdefault(e["key"], {
                "strings": {**blank, **self.defaults[e["key"]]["defaults"]},
                "source": "",
            })
            # wrapped in braces so the values stand out in the game's menus
            row["strings"][e["col_name"]] = "{{{" + str(e["assigned_pointer"]) + "}}}"
        os.makedirs(STATE_DIR, exist_ok=True)
        path = self._test_soundtrack_path()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(st, f, indent=2)
        return path

    def _set_busy(self, busy):
        # Disabling the whole wizard covers every button and page; QWizard
        # re-evaluates its own button states afterwards, so nothing gets stuck.
        self.setEnabled(not busy)

    def _run_workers(self, factories, title, on_done, on_error=None):
        """Run workers one after another on background threads, showing progress."""
        try:
            with open(SETTINGS_FILE, "r") as f:
                settings = json.load(f)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read settings:\n{e}")
            if on_error:
                on_error()
            return

        self._set_busy(True)
        self.progress = ProgressWidget(title)
        self.progress.worker_thread = None
        self.progress.show()
        run = {"failed": False}

        def finish_failed(err):
            if run["failed"]:
                return
            run["failed"] = True
            self.progress.close()
            self._set_busy(False)
            QMessageBox.critical(self, "Critical Error", f"{title} failed: {err}")
            if on_error:
                on_error()

        def start(i):
            if run["failed"]:
                return
            if i >= len(factories):
                self.progress.close()
                self._set_busy(False)
                on_done()
                return
            thread = QThread()
            worker = factories[i](settings)
            worker.moveToThread(thread)
            # Don't hand the thread to the progress widget: it's deleted via
            # deleteLater() as soon as it finishes, and the widget's closeEvent
            # would then touch a dead QThread.
            self.progress.worker_thread = None

            thread.started.connect(worker.run)
            worker.progress_changed.connect(self.progress.set_progress)
            worker.finished.connect(thread.quit)
            worker.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(lambda: start(i + 1))
            worker.error.connect(lambda err: (thread.quit(), finish_failed(err)))

            # keep references alive for the duration of the run
            self._thread, self._worker = thread, worker
            thread.start()

        start(0)

    def _reset_factory(self):
        return lambda settings: ResetWorker(settings)

    def _write_factory(self, soundtrack_path):
        ptrs_name = self.ptrs_file
        return lambda settings: WriteWorker(settings, soundtrack_path, ptrs_name)

    def _locked_cell_groups(self):
        """Each locked (album/artist) cell is its own group; stream is never disambiguatable."""
        groups = []
        for r in range(self.table.rowCount()):
            if self.table.isRowHidden(r):
                continue
            for c in (2, 3):
                if isinstance(self.table.cellWidget(r, c), LockedCellWidget):
                    groups.append([(r, c)])
        return groups

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def do_run(self):
        """Round 0: assign a unique pointer value to every target cell and apply it."""
        try:
            ptrs = self._load_ptrs()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read pointers file:\n{e}")
            return

        keys = list(self.defaults.keys())

        # every cell (not just the first of each synced set) gets its own pointer
        targets = [(cell, False) for group in self.synced_cells for cell in group]
        if self.locked_checkbox.isChecked():
            targets += [(cell, True) for group in self._locked_cell_groups() for cell in group]

        used_pointers = set()
        skipped = []
        state = []

        for cell_id, ((row, col), locked) in enumerate(targets):
            key = keys[row]
            col_name = COL_NAMES.get(col)
            if not col_name or key not in ptrs:
                continue

            assigned = None
            for ptr in self._pointer_options(ptrs, key, col_name):
                if ptr not in used_pointers:
                    assigned = ptr
                    used_pointers.add(ptr)
                    break

            if assigned is None:
                skipped.append(row + 1)
                continue

            state.append({
                "group": cell_id,  # one cell per group
                "locked": locked,
                "row": row,
                "key": key,
                "col": col,
                "col_name": col_name,
                "title": ptrs[key]["strings"].get("title", key),
                "original_value": self._real_string(ptrs, key, col_name),
                "assigned_pointer": assigned,
                "found": None,
                "gave_up": False,
                "tried": [],
            })

        if not state:
            QMessageBox.warning(self, "Nothing to do", "No cells could be assigned a unique pointer.")
            return

        try:
            original_ptrs = self._load_ptrs()  # for rollback if applying fails
            self._apply_overrides(ptrs, state)
            self._write_ptrs(ptrs)
            self._write_state(state, set(), 0)
            self._set_in_progress(True)
            soundtrack = self._write_test_soundtrack(state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not save state:\n{e}")
            return

        if skipped:
            rows = ", ".join(str(r) for r in skipped)
            QMessageBox.warning(
                self, "Warning",
                f"Could not find a unique pointer for these rows, so they were skipped:\n{rows}",
            )

        def done():
            self.state = state
            self.dead = set()
            self.round_offset = 0
            self.dirty = True
            self.rounds = [self._new_round(state, set())]
            self._create_round_pages(0)
            self._show_pointers_in_table(state)
            self._advance()

        def rollback():
            try:
                self._write_ptrs(original_ptrs)
                self._delete_state()
                self._set_in_progress(False)
            except Exception as e:
                QMessageBox.warning(self, "Warning", f"Could not roll back changes:\n{e}")

        # restore a clean game first, then apply the pointer-value strings
        self._run_workers(
            [self._reset_factory(), self._write_factory(soundtrack)],
            "Applying", done, on_error=rollback,
        )

    def _submit_round(self, i):
        """Next / Finish on round i's entry page."""
        rows = self.rounds[i]["rows"]
        snapshot = self.rounds[i]["state_before"]

        # ---- read and validate the inputs ----
        results = {}  # group -> pointer seen, or None for "Unchanged"
        for group, edit, unchanged in rows:
            if unchanged is not None and unchanged.isChecked():
                results[group] = None
                continue
            text = edit.text().strip()
            if not text:
                QMessageBox.warning(
                    self, "Incomplete",
                    "Please enter a value for every cell, or tick \"Unchanged\" if its text didn't change.",
                )
                return
            try:
                # accept "80391" as well as "{{{80391}}}"
                results[group] = int(text.strip("{} "))
            except ValueError:
                QMessageBox.warning(self, "Invalid Input", f"'{text}' is not a valid pointer value.")
                return

        seen = [v for v in results.values() if v is not None]
        if len(set(seen)) != len(seen):
            QMessageBox.warning(self, "Duplicate Values", "Each value can only be entered once.")
            return

        assigned = {e["assigned_pointer"] for e in self._pending(snapshot)}
        for v in seen:
            if v not in assigned:
                QMessageBox.warning(
                    self, "No Match",
                    f"Pointer {v} was not written this round. Please check your values.",
                )
                return

        signature = tuple(sorted((g, -1 if v is None else v) for g, v in results.items()))

        # Came back here and changed nothing: the game already shows the next round.
        if i + 1 < len(self.rounds) and self.rounds[i]["signature"] == signature:
            self._advance()
            return

        # ---- fold this round's results into the state ----
        state = copy.deepcopy(snapshot)
        dead = set(self.rounds[i]["dead_before"])
        seen_set = set(seen)
        for e in state:
            g = e["group"]
            if g not in results:
                continue
            if results[g] is None:
                e["tried"].append(e["assigned_pointer"])  # that pointer isn't what the game displays
            else:
                e["found"] = results[g]
            e["assigned_pointer"] = None
        dead |= {p for p in assigned if p not in seen_set}

        unknown = [e for e in state if e.get("found") is None and not e.get("gave_up")]
        if not unknown:
            self._finish(state, dead, [])
            return

        # ---- pick new pointers for the unknowns ----
        try:
            ptrs = self._load_ptrs()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read pointers file:\n{e}")
            return

        used = {e["found"] for e in state if e.get("found") is not None} | dead
        for e in unknown:
            nxt = next(
                (p for p in self._pointer_options(ptrs, e["key"], e["col_name"])
                 if p not in used and p not in e["tried"]),
                None,
            )
            if nxt is None:
                e["gave_up"] = True
            else:
                e["assigned_pointer"] = nxt
                used.add(nxt)
        gave_up_now = [e for e in unknown if e["gave_up"]]

        if not self._pending(state):
            # every remaining cell is out of pointers: nothing left to test
            self._finish(state, dead, gave_up_now)
            return

        self._start_round(i + 1, state, dead, signature, gave_up_now)

    def _start_round(self, next_i, state, dead, signature, gave_up_now):
        """Write the test strings for the next round, apply them, then move on to its pages."""
        committed_state, committed_dead = self.state, self.dead
        number = self.round_offset + next_i
        try:
            ptrs = self._load_ptrs()
            self._apply_overrides(ptrs, state)
            self._write_ptrs(ptrs)
            self._write_state(state, dead, number)
            soundtrack = self._write_test_soundtrack(state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not save state:\n{e}")
            return

        def done():
            # a re-submit after going Back replaces whatever rounds came after this one
            self._truncate_rounds(next_i)
            self.rounds[next_i - 1]["signature"] = signature
            self.state, self.dead = state, dead
            self.rounds.append(self._new_round(state, dead))
            self._create_round_pages(next_i)
            self._show_pointers_in_table(state)
            if gave_up_now:
                self._warn_gave_up(gave_up_now)
            self._advance()

        def rollback():
            # put the files back the way the committed rounds left them
            try:
                ptrs = self._load_ptrs()
                self._apply_overrides(ptrs, committed_state)
                self._write_ptrs(ptrs)
                self._write_state(committed_state, committed_dead, self.round_offset + len(self.rounds) - 1)
            except Exception as e:
                QMessageBox.warning(self, "Warning", f"Could not roll back changes:\n{e}")

        self._run_workers(
            [self._reset_factory(), self._write_factory(soundtrack)],
            "Applying", done, on_error=rollback,
        )

    def _warn_gave_up(self, cells):
        names = ", ".join(sorted({f"{e.get('title', e['key'])} ({e['col_name']})" for e in cells}))
        QMessageBox.warning(
            self, "Out of pointers",
            f"Every available pointer for these cells has been tried, so they were left un-disambiguated:\n{names}",
        )

    def _finish(self, state, dead, gave_up_now):
        """No cells left to test: write the final overrides, restore the game and close."""
        try:
            ptrs = self._load_ptrs()
            self._apply_overrides(ptrs, state)  # found cells keep their pointer, the rest are cleared
            self._write_ptrs(ptrs)
            self._delete_state()
            self._set_in_progress(False)
            self.dirty = True
            self._restore_table_text(state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to apply disambiguations:\n{e}")
            return

        if gave_up_now:
            self._warn_gave_up(gave_up_now)

        # take the temporary pointer-value strings back out of the game
        self._run_workers([self._reset_factory()], "Restoring", self._accept_now)

    def do_undo(self):
        """Restore all cells to original values, clear state and settings flag."""
        try:
            ptrs = self._load_ptrs()
            for e in self.state:
                self._drop_override(ptrs, e["key"], e["col_name"])
            self._write_ptrs(ptrs)
            self._delete_state()
            self._set_in_progress(False)
            self.dirty = True
            self._restore_table_text(self.state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to undo disambiguations:\n{e}")
            return

        self._run_workers([self._reset_factory()], "Restoring", self._accept_now)

    def reject(self):
        # Close leaves the run in progress (state is saved, reopening resumes)
        # and deliberately does NOT trigger a table refresh, so the pointer
        # values written into the table stay visible for inspection.
        super().reject()