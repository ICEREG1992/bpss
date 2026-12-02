import json
import os

from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QLineEdit, QFormLayout, QFrame, QWidget, QMessageBox, QCheckBox,
    QStackedWidget, QTableWidgetItem, QInputDialog
)
from PyQt5.QtCore import Qt, QThread
from PyQt5.QtGui import QIcon

from Helpers import resource_path
from Workers import ResetWorker, WriteWorker
from widgets.LockedCell import LockedCellWidget
from widgets.Progress import ProgressWidget

STATE_DIR = "temp"
SETTINGS_FILE = "settings.json"

COL_NAMES = {1: "title", 2: "album", 3: "artist", 4: "stream"}


class DisambiguateAllDialog(QDialog):

    def __init__(self, ptrs_hash, synced_cells, table, defaults, parent=None):
        super().__init__(parent)
        self.ptrs_hash = ptrs_hash
        self.synced_cells = synced_cells
        self.table = table
        self.defaults = defaults
        self.ptrs_file = ptrs_hash + ".json"
        self.state_file = os.path.join(STATE_DIR, f"{ptrs_hash}_disambiguate.json")
        self.state = []
        self.entries = []   # (group_id, [state entries], QLineEdit)
        self.dirty = False

        self.setWindowTitle("Disambiguate All")
        self.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        self.setFixedSize(500, 400)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_info_page())
        self.stack.addWidget(self._build_running_page())
        self.stack.addWidget(self._build_entry_page())
        root.addWidget(self.stack)
        root.addWidget(self._build_button_bar())

        if self._is_in_progress() and self._load_state():
            self._refresh_running_page()
            self._show_page(1)
        else:
            self._show_page(0)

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
            "\t5. Once you're done, press Next and enter those values.\n"
            "\t6. Press Finish to lock in your changes.\n\n"
            "To disambiguate locked cells with this tool, tick the box below. "
            "When you click Run, you'll see a new button labeled \"The game crashed\". "
            "During step 3, make sure you preview every track. "
            "If the game crashes, press that button. "
            "Continue until the game does not crash."
        )
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(body)

        self.locked_checkbox = QCheckBox("Also disambiguate locked cells")
        layout.addWidget(self.locked_checkbox)

        layout.addStretch()
        return page

    def _build_running_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setAlignment(Qt.AlignTop)

        self.running_label = QLabel()
        self.running_label.setWordWrap(True)
        self.running_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(self.running_label)

        layout.addStretch()
        return page

    def _build_entry_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        self.entry_inner = QWidget()
        self.form_layout = QFormLayout(self.entry_inner)
        self.form_layout.setContentsMargins(20, 16, 20, 16)
        self.form_layout.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.form_layout.setVerticalSpacing(10)

        scroll.setWidget(self.entry_inner)
        layout.addWidget(scroll)
        return page

    def _build_button_bar(self):
        bar = QFrame()
        bar.setFrameShape(QFrame.StyledPanel)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 8, 10, 8)

        self.undo_btn = QPushButton("Undo")
        self.undo_btn.clicked.connect(self.do_undo)

        self.crashed_btn = QPushButton("The game crashed")
        self.crashed_btn.clicked.connect(self.do_crashed)

        self.back_btn = QPushButton("Back")
        self.back_btn.clicked.connect(self.do_back)

        self.run_btn = QPushButton("Run")
        self.run_btn.clicked.connect(self.do_run)

        self.next_btn = QPushButton("Next")
        self.next_btn.clicked.connect(self.do_next)

        self.finish_btn = QPushButton("Finish")
        self.finish_btn.clicked.connect(self.do_apply)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)

        lay.addWidget(self.undo_btn)
        lay.addWidget(self.crashed_btn)
        lay.addWidget(self.back_btn)
        lay.addStretch()
        lay.addWidget(self.run_btn)
        lay.addWidget(self.next_btn)
        lay.addWidget(self.finish_btn)
        lay.addWidget(self.cancel_btn)
        return bar

    def _show_page(self, page):
        self.stack.setCurrentIndex(page)

        self.undo_btn.setVisible(page in (1, 2))
        # only relevant while locked cells are among the ones disambiguated
        self.crashed_btn.setVisible(page == 1 and self._has_locked())
        self.back_btn.setVisible(page == 2)
        self.run_btn.setVisible(page == 0)
        self.next_btn.setVisible(page == 1)
        self.finish_btn.setVisible(page == 2)

        for btn in (self.run_btn, self.next_btn, self.finish_btn):
            btn.setDefault(False)
        {0: self.run_btn,
         1: self.next_btn,
         2: self.finish_btn}[page].setDefault(True)

    def _refresh_running_page(self):
        groups = self._groups()
        locked = [g for g, ents in groups.items() if ents[0].get("locked")]
        text = (
            "All synced cells now have a unique pointer value.\n\n"
            "\t1. Launch Burnout Paradise.\n"
            "\t2. Go to Settings > Audio Settings > EA Trax > Customize.\n"
            "\t3. Preview every track and write down the order of the values.\n\n"
            "If the game crashes, press \"The game crashed\" and pick the song that crashed, then try again. "
            "Continue until the game does not crash, then press Next."
        )
        text += f"\n\nCells disambiguated: {len(groups)}"
        if locked:
            text += f" ({len(locked)} locked)"
        self.running_label.setText(text)
        self.crashed_btn.setVisible(self.stack.currentIndex() == 1 and bool(locked))

    def _populate_entry_page(self):
        # clear old rows
        while self.form_layout.rowCount():
            self.form_layout.removeRow(0)
        self.entries = []

        for i, (group_id, ents) in enumerate(self._groups().items()):
            e = ents[0]
            label = QLabel(
                f"{i + 1}. {e.get('title', e['key'])} \u2014 {e['col_name']}: {e['original_value']}"
            )
            label.setWordWrap(True)

            line_edit = QLineEdit()
            line_edit.setPlaceholderText("Enter pointer value seen in-game...")

            self.form_layout.addRow(label, line_edit)
            self.entries.append((group_id, ents, line_edit))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _has_locked(self):
        return any(e.get("locked") for e in self.state)

    def _groups(self):
        """State entries bucketed by group id, in run order."""
        groups = {}
        for e in self.state:
            groups.setdefault(e["group"], []).append(e)
        return groups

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
                self.state = json.load(f)
            return True
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read state file:\n{e}")
            self.state = []
            return False

    def _write_state(self, state):
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(self.state_file, "w") as f:
            json.dump(state, f, indent=2)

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

    def _set_table_text(self, row, col, text, tooltip=""):
        item = self.table.item(row, col)
        target = item if item is not None else self.table.cellWidget(row, col)
        if target is None or not hasattr(target, "setText"):
            return
        target.setText(text)
        if item is not None:
            item.setToolTip(tooltip)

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

    def _show_pointers_in_table(self, state):
        """Mirror the {{{ptr}}} strings written to the game into the main table."""
        self.table.blockSignals(True)  # avoid change-tracking and synced-cell propagation
        try:
            for e in state:
                if "row" not in e:
                    continue
                text = "{{{" + str(e["assigned_pointer"]) + "}}}"
                row, col = e["row"], e["col"]
                if isinstance(self.table.cellWidget(row, col), LockedCellWidget):
                    # locked cells become editable (disambiguated) cells
                    self._make_locked_cell_editable(row, col, text, e["original_value"], e["assigned_pointer"])
                else:
                    # synced cell: becomes a disambiguated item, keeping its colour for undo
                    old = self.table.item(row, col)
                    prev = old.background() if old is not None else None
                    item = QTableWidgetItem(QIcon(resource_path("media/star.png")), text)
                    item.disambiguated = True
                    item.prev_color = prev
                    item.setToolTip(str(e["assigned_pointer"]))
                    self.table.setItem(row, col, item)
        finally:
            self.table.blockSignals(False)

    def _restore_table_text(self, state):
        self.table.blockSignals(True)
        try:
            for e in state:
                if "row" not in e:
                    continue
                row, col = e["row"], e["col"]
                if e.get("locked"):
                    # put the locked widget back, like BPSS.undisambiguate_cell
                    self.table.setItem(row, col, None)
                    self.table.setCellWidget(row, col, LockedCellWidget(e["original_value"]))
                else:
                    old = self.table.item(row, col)
                    prev = getattr(old, "prev_color", None)
                    item = QTableWidgetItem(e["original_value"])
                    if prev is not None:
                        item.setBackground(prev)
                    self.table.setItem(row, col, item)
        finally:
            self.table.blockSignals(False)

    def _write_test_soundtrack(self, state):
        """
        Temp soundtrack whose strings are the assigned pointer values, so the
        game shows each cell's pointer on screen once it's applied.
        """
        blank = {"title": "", "album": "", "artist": "", "stream": ""}
        st = {}
        for e in state:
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
        for btn in (self.undo_btn, self.crashed_btn, self.back_btn, self.run_btn,
                    self.next_btn, self.finish_btn, self.cancel_btn):
            btn.setEnabled(not busy)
        self.stack.setEnabled(not busy)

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
        """Assign a unique pointer value to every target cell and save state."""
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
                "group": cell_id,  # one cell per group now
                "locked": locked,
                "row": row,
                "key": key,
                "col": col,
                "col_name": col_name,
                "title": ptrs[key]["strings"].get("title", key),
                "original_value": self._real_string(ptrs, key, col_name),
                "assigned_pointer": assigned,
            })
            ptrs[key].setdefault("overrides", {})[col_name] = assigned

        if not state:
            QMessageBox.warning(self, "Nothing to do", "No cells could be assigned a unique pointer.")
            return

        try:
            original_ptrs = self._load_ptrs()  # for rollback if applying fails
            self._write_ptrs(ptrs)
            self._write_state(state)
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
            self.dirty = True
            self._show_pointers_in_table(state)
            self._refresh_running_page()
            self._show_page(1)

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

    def do_crashed(self):
        """Ask which song crashed, switch that song's locked cells to a different pointer, then retest."""
        locked_entries = [e for e in self.state if e.get("locked")]
        if not locked_entries:
            self.crashed_btn.setVisible(False)
            return

        # one choice per song that still has locked cells disambiguated
        choices = {}
        for e in locked_entries:
            if e["key"] in choices.values():
                continue
            n = e["row"] + 1 if "row" in e else "?"
            choices[f"{n}. {e.get('title', e['key'])}"] = e["key"]

        label, ok = QInputDialog.getItem(
            self, "The game crashed", "Which song crashed?",
            list(choices.keys()), 0, False,
        )
        if not ok:
            return
        crashed_key = choices[label]

        # The crash means these cells are pointing at the wrong pointer (e.g. the
        # song's stream pointer instead of its text pointer). Give each one the
        # next candidate it hasn't tried yet and retest.
        crashed = [e for e in locked_entries if e["key"] == crashed_key]
        out_of_options = []
        try:
            ptrs = self._load_ptrs()
            taken = {e["assigned_pointer"] for e in self.state}
            for e in crashed:
                tried = e.setdefault("tried", [])
                tried.append(e["assigned_pointer"])
                taken.discard(e["assigned_pointer"])
                nxt = next(
                    (p for p in self._pointer_options(ptrs, e["key"], e["col_name"])
                     if p not in taken and p not in tried),
                    None,
                )
                if nxt is None:
                    out_of_options.append(e)
                    continue
                e["assigned_pointer"] = nxt
                taken.add(nxt)
                ptrs[e["key"]].setdefault("overrides", {})[e["col_name"]] = nxt

            # a cell with no untried pointers left can't be disambiguated: back it out
            for e in out_of_options:
                self._drop_override(ptrs, e["key"], e["col_name"])
            new_state = [e for e in self.state if e not in out_of_options]

            self._write_ptrs(ptrs)
            self._write_state(new_state)
            soundtrack = self._write_test_soundtrack(new_state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to switch pointers:\n{e}")
            return

        # reflect the new pointer values in the table
        self.table.blockSignals(True)
        try:
            for e in crashed:
                if e in out_of_options or "row" not in e:
                    continue
                item = self.table.item(e["row"], e["col"])
                if item is not None:
                    item.setText("{{{" + str(e["assigned_pointer"]) + "}}}")
                    item.setToolTip(str(e["assigned_pointer"]))
        finally:
            self.table.blockSignals(False)
        self._restore_table_text(out_of_options)

        self.state = new_state
        self._refresh_running_page()

        if out_of_options:
            names = ", ".join(sorted({f"{e.get('title', e['key'])} ({e['col_name']})" for e in out_of_options}))
            QMessageBox.warning(
                self, "Out of pointers",
                "Every available pointer for these cells has been tried, so they were left "
                f"un-disambiguated:\n{names}",
            )

        # re-apply with the new pointers so the game can be retested
        self._run_workers(
            [self._reset_factory(), self._write_factory(soundtrack)],
            "Applying", lambda: None,
        )

    def do_back(self):
        self._show_page(1)

    def do_next(self):
        self._populate_entry_page()
        self._show_page(2)

    def do_apply(self):
        """Match entered in-game values back to assigned pointers and write final overrides."""
        parsed = []
        for group_id, ents, line_edit in self.entries:
            text = line_edit.text().strip()
            if not text:
                QMessageBox.warning(self, "Incomplete", "Please fill in all fields before finishing.")
                return
            try:
                # accept "80391" as well as "{{{80391}}}"
                parsed.append(int(text.strip("{} ")))
            except ValueError:
                QMessageBox.warning(self, "Invalid Input", f"'{text}' is not a valid pointer value.")
                return

        if len(set(parsed)) != len(parsed):
            QMessageBox.warning(self, "Duplicate Values", "Each value can only be entered once.")
            return

        assigned = {e["assigned_pointer"] for e in self.state}
        for seen in parsed:
            if seen not in assigned:
                QMessageBox.warning(
                    self, "No Match",
                    f"Pointer {seen} was not assigned during this run. Please check your values.",
                )
                return

        try:
            ptrs = self._load_ptrs()
            # each input belongs to exactly one cell: the value seen for that
            # cell in-game becomes that cell's override
            for (group_id, ents, _), seen in zip(self.entries, parsed):
                for e in ents:
                    ptrs[e["key"]].setdefault("overrides", {})[e["col_name"]] = seen
            self._write_ptrs(ptrs)
            self._delete_state()
            self._set_in_progress(False)
            self.dirty = True
            self._restore_table_text(self.state)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to apply disambiguations:\n{e}")
            return

        # take the temporary pointer-value strings back out of the game
        self._run_workers([self._reset_factory()], "Restoring", self.accept)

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

        self._run_workers([self._reset_factory()], "Restoring", self.accept)

    def reject(self):
        # Cancel leaves the run in progress (state is saved, reopening resumes)
        # and deliberately does NOT trigger a table refresh, so the pointer
        # values written into the table stay visible for inspection.
        super().reject()