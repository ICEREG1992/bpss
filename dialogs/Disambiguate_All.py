import copy
import json
import os

from PyQt5.QtWidgets import (
    QDialog, QWizard, QWizardPage, QVBoxLayout, QGridLayout, QLabel, QScrollArea, QStyle,
    QLineEdit, QFrame, QWidget, QMessageBox, QCheckBox, QTableWidgetItem
)
from PyQt5.QtCore import Qt, QThread, QTimer
from PyQt5.QtGui import QIcon, QBrush, QColor

from Helpers import resource_path, col_to_key
from Workers import ResetWorker, WriteWorker
from widgets.LockedCell import LockedCellWidget
from widgets.Progress import ProgressWidget

STATE_DIR = "temp"
SETTINGS_FILE = "settings.json"


class DisambiguateAllDialog(QWizard):
    # Pages: 0 info, 1 running, 2 entry.
    #
    # Each entry in self.state is one cell: group, locked, row, key, col, col_name, title,
    # original_value, assigned_pointer (written to the game for the test), found (pointer
    # identified for this cell).

    def __init__(self, ptrs_hash, table, defaults, parent=None):
        super().__init__(parent)
        self.ptrs_hash = ptrs_hash
        self.table = table
        self.defaults = defaults
        self.ptrs_file = ptrs_hash + ".json"
        self.state_file = os.path.join(STATE_DIR, f"{ptrs_hash}_disambiguate.json")
        self.dirty = False
        self.skip_validation = False

        self.state = []
        self.rows = []  # entry page inputs: (group, QLineEdit, QCheckBox or None)

        self.setWindowTitle("Disambiguate All")
        self.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        self.setFixedSize(500, 400)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setWizardStyle(QWizard.ClassicStyle)  # Aero puts the Back button in the title bar

        self.setOption(QWizard.HaveCustomButton1, True)
        self.undo_btn = self.button(QWizard.CustomButton1)
        self.setButtonText(QWizard.CustomButton1, "Undo")
        self.next_btn = self.button(QWizard.CommitButton)
        self.setButtonText(QWizard.CommitButton, "Next")
        self.setButtonText(QWizard.CancelButton, "Close")
        self.setButtonLayout([
            QWizard.CustomButton1, QWizard.BackButton,
            QWizard.Stretch,
            QWizard.NextButton, QWizard.CommitButton, QWizard.FinishButton,
            QWizard.CancelButton,
        ])
        self.undo_btn.clicked.connect(self.do_undo)

        self.setPage(0, self.build_info_page())
        self.currentIdChanged.connect(self.on_page_changed)

        # Resume a run that was closed partway through
        try:
            with open(SETTINGS_FILE, "r") as f:
                in_progress = self.ptrs_hash in json.load(f).get("disambiguating", [])
        except Exception:
            in_progress = False
        if in_progress:
            try:
                with open(self.state_file, "r") as f:
                    self.state = json.load(f)
            except Exception as err:
                QMessageBox.critical(self, "Error", f"Could not read state file:\n{err}")
                self.state = []
            else:
                self.setPage(1, self.build_running_page())
                self.setPage(2, self.build_entry_page())
                self.update_table(self.state, True)
                self.setStartId(1)

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------

    def build_info_page(self):
        page = QWizardPage()
        page.setCommitPage(True)  # later pages can't go Back to this one
        # The later pages don't exist yet, so without this Qt sees no next page and shows Finish
        page.nextId = lambda: 1
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setAlignment(Qt.AlignTop)

        body = QLabel(
            "This tool will help you disambiguate all synced and locked cells at once.\n\n"
            "\t1. Click Run. This sets every cell to a unique pointer value and applies them to the game.\n"
            "\t2. Launch Burnout Paradise.\n"
            "\t3. Go to Settings > Audio Settings > EA Trax > Customize.\n"
            "\t4. Write down the order of the values.\n"
            "\t5. Once you're done, press Next and enter those values. "
            "Tick \"Unchanged\" for any locked cell whose text didn't change.\n"
            "\t6. Press Finish to lock in your changes.\n\n"
            "Don't preview any tracks while testing: a locked cell can share its pointer "
            "with the song's stream name, and the game crashes if it tries to stream a changed name."
        )
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(body)
        layout.addStretch()
        return page

    def build_running_page(self):
        page = QWizardPage()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 10)
        layout.setAlignment(Qt.AlignTop)

        label = QLabel(
            "All synced and locked cells now have a unique pointer value.\n\n"
            "\t1. Launch Burnout Paradise.\n"
            "\t2. Go to Settings > Audio Settings > EA Trax > Customize.\n"
            "\t3. Write down the value shown for each cell, then press Next.\n\n"
            f"Cells being tested: {len(self.state)}"
        )
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(label)
        layout.addStretch()
        return page

    def build_entry_page(self):
        page = QWizardPage()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # One block per song: a title line, then an artist line and an album line.
        #   12. Song Title          Unchanged [ ] [input]
        #       Song Artist         Unchanged [ ] [input]
        #       Song Album          Unchanged [ ] [input]
        # Input boxes only appear on lines whose cell is being tested, tickboxes only on locked cells.
        songs = {}
        for e in self.state:
            songs.setdefault(e["row"], []).append(e)

        inner = QWidget()
        grid = QGridLayout(inner)
        grid.setContentsMargins(16, 16, 16, 16)
        grid.setVerticalSpacing(6)
        grid.setHorizontalSpacing(6)

        # The label takes every pixel the checkbox and input columns leave free (8 is slack for the wizard frame)
        label_width = (
            self.width() - 32 - self.style().pixelMetric(QStyle.PM_ScrollBarExtent)
            - 100 - QCheckBox("Unchanged").sizeHint().width() - 2 * 6 - 8
        )

        rows = []
        grid_row = 0
        for song_row, cells in songs.items():
            by_name = {e["col_name"]: e for e in cells}
            key = cells[0]["key"]
            number_item = self.table.item(song_row, 0)
            number = number_item.text() if number_item is not None else str(song_row + 1)

            lines = [(by_name.get("title"), f"{number}. ", cells[0]["title"], 0)]
            for name in ("artist", "album"):
                lines.append((by_name.get(name), "", self.defaults[key]["defaults"].get(name, ""), 22))

            for n, (cell, prefix, text, indent) in enumerate(lines):
                label = QLabel()
                label.setIndent(indent)
                label.setFixedWidth(label_width)
                if n == 0:
                    font = label.font()
                    font.setBold(True)
                    label.setFont(font)
                grid.addWidget(label, grid_row, 0)

                # Elided by hand so a long title can't widen the fixed-size wizard
                def set_label(value, label=label, prefix=prefix, indent=indent):
                    label.setText(label.fontMetrics().elidedText(prefix + value, Qt.ElideRight, label_width - indent))
                    label.setToolTip(prefix + value)
                set_label(text)

                if cell is not None:
                    edit = QLineEdit()
                    edit.setFixedWidth(100)
                    edit.setPlaceholderText("Pointer value")
                    grid.addWidget(edit, grid_row, 2)
                    edit.textChanged.connect(lambda t, f=set_label, d=text: f("{{{" + t.strip("{} ") + "}}}" if t else d))

                    # Locked cells may share a pointer with the stream name, which the game never shows
                    unchanged = None
                    if cell["locked"]:
                        unchanged = QCheckBox("Unchanged")
                        unchanged.setLayoutDirection(Qt.RightToLeft)  # box after the text
                        unchanged.toggled.connect(edit.setDisabled)
                        unchanged.toggled.connect(lambda checked, ed=edit: ed.clear() if checked else None)
                        grid.addWidget(unchanged, grid_row, 1)
                    rows.append((cell["group"], edit, unchanged))
                grid_row += 1

            grid.setRowMinimumHeight(grid_row, 12)  # gap between songs
            grid_row += 1

        grid.setRowStretch(grid_row, 1)
        self.rows = rows

        scroll.setWidget(inner)
        layout.addWidget(scroll)
        return page

    def on_page_changed(self, page_id):
        self.undo_btn.setVisible(page_id != 0)
        self.next_btn.setText("Next" if page_id != 0 else "Run")

        # QWizard re-applies its own Back visibility while switching pages, so hide it a tick later.
        # There's nothing to go back to on the info page or the running page (you can't un-run).
        QTimer.singleShot(0, lambda: self.button(QWizard.BackButton).setVisible(self.currentId() not in (0, 1)))

    def validateCurrentPage(self):
        # Next on the info page and Finish do their work on background threads, so they start it and
        # return False. The completion callbacks then move the wizard on through advance() or QDialog.done().
        if self.skip_validation:
            return True
        page_id = self.currentId()
        if page_id == 0:
            self.do_run()
            return False
        if page_id == 2:
            self.do_finish()
            return False
        return True

    def advance(self):
        self.skip_validation = True
        try:
            self.next()
        finally:
            self.skip_validation = False

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------

    def load_ptrs(self):
        with open(self.ptrs_file, "r") as f:
            return json.load(f)

    def write_ptrs(self, ptrs):
        with open(self.ptrs_file, "w") as f:
            json.dump(ptrs, f, indent=2)

    def set_in_progress(self, active):
        try:
            with open(SETTINGS_FILE, "r") as f:
                settings = json.load(f)
            disambiguating = [h for h in settings.get("disambiguating", []) if h != self.ptrs_hash]
            if active:
                disambiguating.append(self.ptrs_hash)
            settings["disambiguating"] = disambiguating
            with open(SETTINGS_FILE, "w") as f:
                json.dump(settings, f, indent=4)
        except Exception as err:
            QMessageBox.warning(self, "Warning", f"Could not update settings:\n{err}")
        if not active and os.path.isfile(self.state_file):
            os.remove(self.state_file)

    def apply_overrides(self, ptrs, state, clear=False):
        for e in state:
            pointer = None
            if not clear:
                pointer = e["found"] if e["found"] is not None else e["assigned_pointer"]
            entry = ptrs[e["key"]]
            if pointer is not None:
                entry.setdefault("overrides", {})[e["col_name"]] = pointer
            elif "overrides" in entry:
                entry["overrides"].pop(e["col_name"], None)
                if not entry["overrides"]:
                    del entry["overrides"]

    def pointer_options(self, ptrs, key, col_name, original):
        options = ptrs[key].get("ptrs", {}).get(col_name, [])
        if not options:
            # Blank strings (FRICTION's album) have no pointers of their own. They share the string with every
            # row that has the same text, and that text can live in more than one place in the vault,
            # so gather the pointers of all of those instances.
            options = []
            for other in ptrs.values():
                if other.get("strings", {}).get(col_name) == original:
                    options += [p for p in other.get("ptrs", {}).get(col_name, []) if p not in options]
        return options

    # ------------------------------------------------------------------
    # Table
    # ------------------------------------------------------------------

    def update_table(self, state, show_pointers):
        # show_pointers=True mirrors each cell's {{{pointer}}} text into the table; False restores
        # every cell to its original text.
        self.table.blockSignals(True)  # avoid change tracking and synced-cell propagation
        try:
            for e in state:
                row, col = e["row"], e["col"]
                item = self.table.item(row, col)
                pointer = None
                if show_pointers:
                    pointer = e["found"] if e["found"] is not None else e["assigned_pointer"]

                if pointer is not None:
                    text = "{{{" + str(pointer) + "}}}"
                    if item is not None and getattr(item, "disambiguated", False):
                        item.setText(text)
                        item.setToolTip(str(pointer))
                        continue
                    new_item = QTableWidgetItem(QIcon(resource_path("media/star.png")), text)
                    new_item.disambiguated = True
                    new_item.setToolTip(str(pointer))
                    if isinstance(self.table.cellWidget(row, col), LockedCellWidget):
                        # BPSS.undisambiguate_cell reads prev_color to rebuild the locked widget
                        new_item.prev_color = e["original_value"]
                        self.table.setCellWidget(row, col, None)
                    else:
                        new_item.prev_color = item.background() if item is not None else None
                    self.table.setItem(row, col, new_item)
                elif e["locked"]:
                    if not isinstance(self.table.cellWidget(row, col), LockedCellWidget):
                        self.table.setItem(row, col, None)
                        self.table.setCellWidget(row, col, LockedCellWidget(e["original_value"]))
                elif item is None or getattr(item, "disambiguated", False):
                    prev = getattr(item, "prev_color", None)
                    new_item = QTableWidgetItem(e["original_value"])
                    # after an app restart prev_color can be an int, which setBackground rejects
                    if isinstance(prev, (QBrush, QColor)):
                        new_item.setBackground(prev)
                    self.table.setItem(row, col, new_item)
        finally:
            self.table.blockSignals(False)

    # ------------------------------------------------------------------
    # Workers
    # ------------------------------------------------------------------

    def run_workers(self, factories, title, on_done, on_error=None):
        try:
            with open(SETTINGS_FILE, "r") as f:
                settings = json.load(f)
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Could not read settings:\n{err}")
            if on_error:
                on_error()
            return

        self.setEnabled(False)
        self.progress = ProgressWidget(title)
        self.progress.worker_thread = None
        self.progress.show()
        run = {"failed": False}

        def finish_failed(err):
            if run["failed"]:
                return
            run["failed"] = True
            self.progress.close()
            self.setEnabled(True)
            QMessageBox.critical(self, "Critical Error", f"{title} failed: {err}")
            if on_error:
                on_error()

        def start(n):
            if run["failed"]:
                return
            if n >= len(factories):
                self.progress.close()
                self.setEnabled(True)
                on_done()
                return
            thread = QThread()
            worker = factories[n](settings)
            worker.moveToThread(thread)

            thread.started.connect(worker.run)
            worker.progress_changed.connect(self.progress.set_progress)
            worker.finished.connect(thread.quit)
            worker.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(lambda: start(n + 1))
            worker.error.connect(lambda err: (thread.quit(), finish_failed(err)))

            self.thread, self.worker = thread, worker  # keep alive for the duration of the run
            thread.start()

        start(0)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def do_run(self):
        try:
            ptrs = self.load_ptrs()
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Could not read pointers file:\n{err}")
            return
        original_ptrs = copy.deepcopy(ptrs)  # for rollback if applying fails

        # Which cells are synced or locked is fixed by defaults.json, so every run tests the same set.
        # Hidden rows (BPR cut songs) aren't in the game's menu, so there's nothing to read back from them.
        keys = list(self.defaults.keys())
        targets = []  # ((row, col), locked)
        for row, key in enumerate(keys):
            if self.table.isRowHidden(row):
                continue
            default = self.defaults[key]
            synced, locked = [], []
            match default["type"]:
                case 0:
                    match default["lock"]:
                        case 1: synced = [2]
                        case 3: synced = [2, 3]
                        case 6: locked = [3]
                        case 7: locked = [2, 3]
                        case 9: synced = [1, 2]
                case 1:
                    synced = [2, 3]
                case 2:
                    synced = [2, 3] if default["lock"] == 1 else [2]
            targets += [((row, col), False) for col in synced]
            targets += [((row, col), True) for col in locked]

        # Every cell gets its own pointer, not just the first of each synced set
        used_pointers = set()
        skipped = []
        state = []
        for cell_id, ((row, col), locked) in enumerate(targets):
            key = keys[row]
            col_name = col_to_key(col)
            if key not in ptrs:
                continue

            # blank scans fall back to the default string
            original = ptrs[key]["strings"].get(col_name, "") or self.defaults[key]["defaults"].get(col_name, "")

            options = self.pointer_options(ptrs, key, col_name, original)
            if len(options) == 1:
                continue  # a single pointer is unambiguous, there is nothing to disambiguate

            assigned = next((p for p in options if p not in used_pointers), None)
            if assigned is None:
                skipped.append(row + 1)
                continue
            used_pointers.add(assigned)

            state.append({
                "group": cell_id,
                "locked": locked,
                "row": row,
                "key": key,
                "col": col,
                "col_name": col_name,
                "title": ptrs[key]["strings"].get("title", key),
                "original_value": original,
                "assigned_pointer": assigned,
                "found": None,
            })
        state.sort(key=lambda e: (e["row"], e["col"]))  # the entry page lists cells in table order

        if not state:
            QMessageBox.warning(self, "Nothing to do", "No cells could be assigned a unique pointer.")
            return
        if skipped:
            QMessageBox.warning(
                self, "Warning",
                "Could not find a unique pointer for these rows, so they were skipped:\n"
                + ", ".join(str(r) for r in skipped),
            )

        # Write the overrides, the state and a test soundtrack in which each cell's text is its pointer value
        try:
            self.apply_overrides(ptrs, state)
            self.write_ptrs(ptrs)
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(self.state_file, "w") as f:
                json.dump(state, f, indent=2)
            self.set_in_progress(True)

            # Only the cells under test get a value; everything else stays at its default text
            blank = {"title": "", "album": "", "artist": "", "stream": ""}
            st = {}
            for e in state:
                row = st.setdefault(e["key"], {
                    "strings": {**blank, **self.defaults[e["key"]]["defaults"]},
                    "source": "",
                })
                # braces make the values stand out in the game's menus
                row["strings"][e["col_name"]] = "{{{" + str(e["assigned_pointer"]) + "}}}"

            soundtrack = os.path.join(STATE_DIR, f"{self.ptrs_hash}_disambiguate.soundtrack")
            with open(soundtrack, "w", encoding="utf-8") as f:
                json.dump(st, f, indent=2)
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Could not save state:\n{err}")
            return

        def on_done():
            self.state = state
            self.dirty = True
            self.setPage(1, self.build_running_page())
            self.setPage(2, self.build_entry_page())
            self.update_table(state, True)
            self.advance()

        def on_error():
            try:
                self.write_ptrs(original_ptrs)
                self.set_in_progress(False)
            except Exception as err:
                QMessageBox.warning(self, "Warning", f"Could not roll back changes:\n{err}")

        # restore a clean game first, then apply the test soundtrack
        self.run_workers(
            [ResetWorker, lambda settings: WriteWorker(settings, soundtrack, self.ptrs_file)],
            "Applying", on_done, on_error,
        )

    def do_finish(self):
        # Read and validate the inputs. results maps group -> pointer seen, or None for "Unchanged"
        results = {}
        for group, edit, unchanged in self.rows:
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
                results[group] = int(text.strip("{} "))  # accepts "80391" as well as "{{{80391}}}"
            except ValueError:
                QMessageBox.warning(self, "Invalid Input", f"'{text}' is not a valid pointer value.")
                return

        seen = {v for v in results.values() if v is not None}
        if len(seen) != len([v for v in results.values() if v is not None]):
            QMessageBox.warning(self, "Duplicate Values", "Each value can only be entered once.")
            return
        assigned = {e["assigned_pointer"] for e in self.state}
        for v in seen:
            if v not in assigned:
                QMessageBox.warning(self, "No Match", f"Pointer {v} was not written. Please check your values.")
                return

        try:
            ptrs = self.load_ptrs()
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Could not read pointers file:\n{err}")
            return

        # Cells the user saw keep the pointer they saw
        for e in self.state:
            if results[e["group"]] is not None:
                e["found"] = results[e["group"]]

        # An "Unchanged" cell's pointer is whichever of its pointers is left once the ones seen elsewhere and
        # the ones that were written but shown nowhere are ruled out. It's only identified if exactly one is left
        # and no other cell claims the same one.
        unseen = assigned - seen
        claims = {}
        for e in self.state:
            if results[e["group"]] is None:
                options = self.pointer_options(ptrs, e["key"], e["col_name"], e["original_value"])
                remaining = [p for p in options if p not in seen and p not in unseen]
                if len(remaining) == 1:
                    claims.setdefault(remaining[0], []).append(e)
        for pointer, claimants in claims.items():
            if len(claimants) == 1:
                claimants[0]["found"] = pointer

        unresolved = [e for e in self.state if e["found"] is None]
        for e in self.state:
            e["assigned_pointer"] = None

        try:
            self.apply_overrides(ptrs, self.state)  # found cells keep their pointer, the rest are cleared
            self.write_ptrs(ptrs)
            self.set_in_progress(False)
            self.dirty = True
            self.update_table(self.state, False)
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Failed to apply disambiguations:\n{err}")
            return

        if unresolved:
            names = ", ".join(sorted({f"{e['title']} ({e['col_name']})" for e in unresolved}))
            QMessageBox.warning(
                self, "Not identified",
                f"These cells couldn't be identified by elimination, so they were left un-disambiguated:\n{names}",
            )

        # take the temporary pointer-value strings back out of the game
        self.run_workers([ResetWorker], "Restoring", lambda: QDialog.done(self, QDialog.Accepted))

    def do_undo(self):
        try:
            ptrs = self.load_ptrs()
            self.apply_overrides(ptrs, self.state, clear=True)
            self.write_ptrs(ptrs)
            self.set_in_progress(False)
            self.dirty = True
            self.update_table(self.state, False)
        except Exception as err:
            QMessageBox.critical(self, "Error", f"Failed to undo disambiguations:\n{err}")
            return

        self.run_workers([ResetWorker], "Restoring", lambda: QDialog.done(self, QDialog.Accepted))