import os
import sys
import json
import hashlib
import zipfile
import shutil
import tempfile
import mutagen

from PyQt5.QtWidgets import (QApplication, QMainWindow, QTableWidget, QHeaderView, QFrame, QVBoxLayout, QWidget, QHBoxLayout, QVBoxLayout,
                            QTableWidgetItem, QHBoxLayout, QWidget, QToolBar, QAction, QStyle, QPushButton, QMessageBox, QFileDialog)
from PyQt5.QtCore import Qt, QThread, QEvent, QItemSelectionModel
from PyQt5.QtGui import QBrush, QColor, QIcon, QPixmap, QKeySequence

from dialogs.Disambiguate import DisambiguateDialog
from dialogs.Settings import SettingsDialog
from dialogs.About import AboutDialog

from widgets.LockedCell import LockedCellWidget
from widgets.FileBrowseCell import FileBrowseCellWidget
from widgets.Progress import ProgressWidget

from Workers import ExportWorker, ResetWorker, WriteWorker, LoadWorker
from Helpers import col_to_key, resource_path, validate_path_rules, coerce_bool, resolve_soundtrack_source, normalize_zip_member
import Platform
import Processing

BLANK_ROW = {'strings': {'title': '', 'album': '', 'artist': '', 'stream': ''}, 'source': ''}

class SoundtrackViewer(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Burnout Paradise Soundtrack Switcher")
        self.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        # Get screen geometry
        screen = QApplication.primaryScreen()
        screen_rect = screen.availableGeometry()

        window_width = 900
        window_height = 600

        # Calculate center position
        center_x = screen_rect.center().x() - window_width // 2
        center_y = screen_rect.center().y() - window_height // 2

        self.setGeometry(center_x, center_y, window_width, window_height)
        self.setFixedSize(window_width, window_height)

        # establish important variables
        self.changes = False
        self.file = None
        self.actions = None
        self.synced_cells = []  # List of lists of (row, column) tuples
        self.defaults_file = resource_path("defaults.json")
        try:
            Platform.migrate_legacy_state()
        except OSError as e:
            print("Could not migrate legacy BPSS state:", e)

        # establish ctrl+up and ctrl+down shortcuts
        self.create_song_actions()

        # Create toolbar
        self.create_toolbar()
        
        # Create central widget to hold table
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        self.layout = QHBoxLayout(central_widget)

        # Load settings
        self.settings = self.load_settings()
        if not self.validate_settings():
            dialog = SettingsDialog(first=True)
            if dialog.exec_():
                print("First time settings updated")
                # force a reload of settings
                self.settings = self.load_settings()
            else:
                print("Settings canceled")
                QMessageBox.warning(self, "Missing Input", "You will be unable to apply new soundtracks until you set all settings.")
        
        # Load defaults
        self.defaults = self.load_defaults()

        # Create table widget
        self.create_table()
        self.changes = False
        self.update_window_title()

        # Add table to layout
        self.layout.addWidget(self.table, 3)

        self.actions = None

        # Create actions widget
        if "actions" in self.settings.keys():
            if self.settings["actions"]:
                self.create_actions()
                self.layout.addWidget(self.actions, 1)
                self.actions_action.setChecked(True)
        else:
            self.settings["actions"] = False
            self.write_settings()
    
    def update_window_title(self):
        base = "Burnout Paradise Soundtrack Switcher"
        file = f"[{self.file}]" if self.file else ""
        change = "*" if self.changes else ""
        self.setWindowTitle(f"{base} {file} {change}")

    def update_toolbar(self):
        if self.file:
            self.reset_button.setToolTip("Reset current soundtrack to file")
        else:
            self.reset_button.setToolTip("Reset current soundtrack to default")
    
    def load_settings(self):
        Platform.migrate_legacy_settings()
        settings_file = Platform.settings_path()
        if os.path.exists(settings_file):
            with open(settings_file, "r", encoding="utf-8") as f:
                settings = json.load(f)
                settings["warn"] = coerce_bool(settings.get("warn", True), default=True)
                settings["mod"] = coerce_bool(settings.get("mod", False), default=False)
                settings["actions"] = coerce_bool(settings.get("actions", False), default=False)
                settings["match"] = coerce_bool(settings.get("match", True), default=True)
                settings["normalize"] = coerce_bool(settings.get("normalize", True), default=True)
                return settings
        return {}
    
    def write_settings(self):
        Platform.atomic_write_json(Platform.settings_path(), self.settings, indent=4)

    def get_last_dir(self):
        last_dir = self.settings.get("last_dir")
        if last_dir and os.path.isdir(last_dir):
            return last_dir
        return ""

    def save_last_dir(self, path):
        if not path:
            return
        folder = os.path.dirname(os.path.abspath(path))
        if folder and self.settings.get("last_dir") != folder:
            self.settings["last_dir"] = folder
            try:
                self.write_settings()
            except OSError as e:
                print("Could not remember last folder:", e)
    
    def load_defaults(self):
        if os.path.exists(self.defaults_file):
            with open(self.defaults_file, "r") as f:
                return json.load(f)
        return {}

    def validate_settings(self):
        required_keys = [
            "game",
            "audio",
            "yap"
        ]

        missing = [v for v in required_keys if not v in self.settings]
        return not missing

    def validate_path(self, path, label, extensions=None):
        normalized, error_title, error_message = validate_path_rules(
            path,
            label,
            extensions=extensions,
            enforce_filename_rules=True,
        )
        if error_message:
            QMessageBox.warning(self, error_title, error_message)
            return None
        return normalized
    
    def get_ptrs_hash(self):
        if "game" in self.settings.keys():
            game = os.path.expanduser(self.settings["game"])
            normalized = os.path.normpath(os.path.abspath(game))
            if Platform.is_windows():
                normalized = os.path.normcase(normalized)
            return hashlib.sha256(normalized.encode()).hexdigest()[:8]
        else:
            return None

    def save_current(self):
        if self.file:
            if not self.write_file():
                return False
            self.changes = False
            self.update_window_title()
            return True
        return self.save_file()

    def confirm_discard_changes(self, action_text):
        if not self.changes:
            return True

        msg = QMessageBox(self)
        msg.setWindowTitle("Unsaved Changes")
        msg.setText(f"You have unsaved changes. Save before {action_text}?")
        msg.setStandardButtons(QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        msg.setDefaultButton(QMessageBox.Save)
        msg.setIcon(QMessageBox.Question)
        msg.setWindowIcon(QIcon(resource_path("media/bpss.png")))

        result = msg.exec_()
        if result == QMessageBox.Save:
            return self.save_current()
        if result == QMessageBox.Discard:
            return True
        return False

    def closeEvent(self, event):
        if self.confirm_discard_changes("closing"):
            event.accept()
        else:
            event.ignore()

    def confirm_action(self, title, text, icon=QMessageBox.Question):
        msg = QMessageBox(self)
        msg.setWindowTitle(title)
        msg.setText(text)
        msg.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        msg.setDefaultButton(QMessageBox.Cancel)
        msg.setIcon(icon)
        msg.setWindowIcon(QIcon(resource_path("media/bpss.png")))
        return msg.exec_() == QMessageBox.Ok

    def create_song_actions(self):
        self.action_move_up = QAction("Move Song Up", self)
        self.action_move_up.setShortcut(QKeySequence("Ctrl+Up"))
        self.action_move_up.setIcon(self.style().standardIcon(QStyle.SP_ArrowUp))
        self.action_move_up.triggered.connect(self.move_song_up)
        self.addAction(self.action_move_up)  # Needed so shortcut works

        self.action_move_down = QAction("Move Song Down", self)
        self.action_move_down.setShortcut(QKeySequence("Ctrl+Down"))
        self.action_move_down.setIcon(self.style().standardIcon(QStyle.SP_ArrowDown))
        self.action_move_down.triggered.connect(self.move_song_down)
        self.addAction(self.action_move_down)

    def create_toolbar(self):
        toolbar = QToolBar("Main Toolbar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContextMenuPolicy(Qt.PreventContextMenu)
        self.addToolBar(toolbar)
        
        # File operations
        new_action = QAction(self.style().standardIcon(QStyle.SP_FileIcon), "New soundtrack", self)
        new_action.setShortcut(QKeySequence("Ctrl+N"))
        new_action.triggered.connect(self.new_file)
        toolbar.addAction(new_action)
        
        open_action = QAction(self.style().standardIcon(QStyle.SP_DialogOpenButton), "Open soundtrack", self)
        open_action.setShortcut(QKeySequence("Ctrl+O"))
        open_action.triggered.connect(self.open_file)
        toolbar.addAction(open_action)
        
        save_action = QAction(self.style().standardIcon(QStyle.SP_DialogSaveButton), "Save soundtrack", self)
        save_action.setShortcut(QKeySequence("Ctrl+S"))
        save_action.triggered.connect(self.save_file)
        toolbar.addAction(save_action)

        export_action = QAction(self.style().standardIcon(QStyle.SP_DriveFDIcon), "Export soundtrack to zip", self)
        export_action.setShortcut(QKeySequence("Ctrl+E"))
        export_action.triggered.connect(self.export_file)
        toolbar.addAction(export_action)
        
        # First vertical spacer
        toolbar.addSeparator()
        
        # Filter/Apply operations
        apply_action = QAction(self.style().standardIcon(QStyle.SP_DialogApplyButton), "Apply to game", self)
        apply_action.setShortcut(QKeySequence("Ctrl+Return"))
        apply_action.triggered.connect(self.apply_action)
        toolbar.addAction(apply_action)
        
        unapply_action = QAction(self.style().standardIcon(QStyle.SP_DialogCancelButton), "Restore default soundtrack to game", self)
        unapply_action.setShortcut(QKeySequence("Ctrl+Shift+Return"))
        unapply_action.triggered.connect(self.unapply_action)
        toolbar.addAction(unapply_action)
        
        self.reset_button = QAction(self.style().standardIcon(QStyle.SP_BrowserReload), "Reset current soundtrack to default", self)
        self.reset_button.setShortcut(QKeySequence("Ctrl+R"))
        self.reset_button.triggered.connect(self.reset_action)
        toolbar.addAction(self.reset_button)
        
        # Second vertical spacer
        toolbar.addSeparator()

        # Actions pane
        self.actions_action = QAction(self.style().standardIcon(QStyle.SP_FileDialogDetailedView), "Actions", self)
        self.actions_action.setShortcut(QKeySequence("Space"))
        self.actions_action.triggered.connect(self.toggle_actions)
        self.actions_action.setCheckable(True)
        toolbar.addAction(self.actions_action)
        
        # Settings and about
        settings_action = QAction(self.style().standardIcon(QStyle.SP_ComputerIcon), "Settings", self)
        settings_action.triggered.connect(self.show_settings)
        toolbar.addAction(settings_action)
        
        about_action = QAction(self.style().standardIcon(QStyle.SP_MessageBoxQuestion), "About", self)
        about_action.triggered.connect(self.show_about)
        toolbar.addAction(about_action)

    def create_table(self):
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(["#", "Title", "Album", "Artist", "Stream", "Source"])
        
        # Hide vertical headers (row numbers on the left)
        self.table.verticalHeader().setVisible(False)
        
        # Enable sorting
        self.table.setSortingEnabled(False)

        # Load table with data
        self.load_data()
        
        # set up item syncing
        self.table.itemChanged.connect(self.handle_item_changed)

        # set up highlighting of locked cells
        self.table.itemSelectionChanged.connect(self.handle_selection_changed)

    def load_data(self):
        # Check for JSON data
        key = str(self.get_ptrs_hash())
        Platform.migrate_legacy_pointer(key)
        filename = Platform.pointer_cache_path(key)
        if os.path.isfile(filename) and not Processing.pointer_cache_matches_game(self.settings, filename):
            print("Pointer cache is out of date; regenerating pointers...")
            for stale_file in (filename, Processing.pointer_meta_path(filename)):
                try:
                    os.remove(stale_file)
                except OSError:
                    pass
        if os.path.isfile(filename):
            self.fill_table()
        else:
            self.start_pointer_scan(str(filename), self.fill_table)

    def start_pointer_scan(self, filename, on_finished):
        print(f"Generating new ptrs for {filename}")

        self.progress = ProgressWidget("Finding pointers...")
        self.progress.show()

        self.thread = QThread()
        self.progress.worker_thread = self.thread
        self.worker = LoadWorker(self.settings, filename)
        self.worker.moveToThread(self.thread)

        # Connect signals
        self.thread.started.connect(self.worker.run)
        self.worker.progress_changed.connect(self.progress.set_progress)
        self.thread.finished.connect(self.progress.close)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.finished.connect(on_finished)
        self.thread.finished.connect(self.thread.deleteLater)

        self.worker.error.connect(self.handle_load_exception)

        self.thread.start()

    def refill_and_reload(self):
        self.fill_table()
        if self.file:
            self.load_file()
        self.changes = False
        self.update_window_title()

    def fill_table(self):
        try:
            self.settings = self.load_settings()
            if not self.get_ptrs_hash():
                return
            key = str(self.get_ptrs_hash())
            Platform.migrate_legacy_pointer(key)
            filename = Platform.pointer_cache_path(key)
            with open(filename, "r", encoding="utf-8") as file:
                ptrs = json.load(file)

            # nuke the current table
            self.table.clearSelection()
            self.table.clearContents()
            self.table.setRowCount(0)
            self.table.setRowCount(len(ptrs))
            
            stock = {}
            backfill = []
            sync = {}
            self.synced_cells = []

            # Populate table
            for row_index, (key, entry) in enumerate(ptrs.items()):
                # if this is BurnoutPR, don't show cut songs
                if "BurnoutPR" in self.settings.get("game", "") and not self.settings.get("mod", False):
                    self.table.setRowHidden(24, True)
                    self.table.setRowHidden(25, True)
                    index_flag = True
                else:
                    self.table.setRowHidden(24, False)
                    self.table.setRowHidden(25, False)
                    index_flag = False

                # Get strings data (title, stream, album, artist)
                strings = entry.get("strings", {})
                title = strings.get("title", "")
                album = strings.get("album", "")
                artist = strings.get("artist", "")
                stream = strings.get("stream", "")
                
                # Get override data
                overrides = entry.get("overrides", {})
                
                # Create index item with proper numeric sorting
                index_item = QTableWidgetItem()
                final_index = row_index + 1 if (not (index_flag and row_index >= 26)) else row_index - 1
                index_item.setData(Qt.DisplayRole, final_index)  # Store as number for sorting
                index_item.setFlags(index_item.flags() & ~Qt.ItemIsEditable)
                index_item.setTextAlignment(Qt.AlignCenter)

                # Create file browse widget with update hook
                file_browse_widget = FileBrowseCellWidget("")
                file_browse_widget.textChanged.connect(self.handle_source_changed)
                
                match self.defaults[key]["type"]:
                    case 0: # regular soundtrack
                        match self.defaults[key]["lock"]:
                            case 0: # no lock
                                self.table.setItem(row_index, 0, index_item)
                                self.table.setItem(row_index, 1, QTableWidgetItem(title))
                                self.table.setItem(row_index, 2, QTableWidgetItem(album))
                                self.table.setItem(row_index, 3, QTableWidgetItem(artist))
                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)
                            case 1: # no album (FRICTION)
                                album_ptrs = entry.get("ptrs").get("album")
                                if len(album_ptrs) > 1:
                                    stock[album] = album_ptrs[1:]
                                    album_color = len(sync)
                                    sync[self.defaults[key]["defaults"]["album"]] = [(row_index, 2)]
                                    self.table.setItem(row_index, 2, self.make_unique_cell(album, album_color))
                                    if overrides.get("album"):
                                        self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, album_color, overrides.get("album")))
                                elif len(album_ptrs) == 0:
                                    backfill.append([row_index, 2, key, 0])
                                else:
                                    self.table.setItem(row_index, 2, QTableWidgetItem(album)) # false alarm, no need for synced cell
                                
                                self.table.setItem(row_index, 0, index_item)
                                self.table.setItem(row_index, 1, QTableWidgetItem(title))
                                # look above for album cell
                                self.table.setItem(row_index, 3, QTableWidgetItem(artist))
                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)
                            case 3: # artist/album sync
                                self.table.setItem(row_index, 0, index_item)
                                self.table.setItem(row_index, 1, QTableWidgetItem(title))

                                sync[self.defaults[key]["defaults"]["album"]] = [(row_index, 2), (row_index, 3)]
                                song_color = list(sync).index(self.defaults[key]["defaults"]["album"])
                                if overrides.get("album"):
                                    self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, song_color, overrides.get("album")))
                                else:
                                    self.table.setItem(row_index, 2, self.make_unique_cell(album, song_color))
                                
                                if overrides.get("artist"):
                                    self.table.setItem(row_index, 3, self.make_disambiguated_cell(artist, song_color, overrides.get("artist")))
                                else:
                                    self.table.setItem(row_index, 3, self.make_unique_cell(artist, song_color))

                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)
                            case 6: # stream/artist sync
                                self.table.setItem(row_index, 0, index_item)
                                self.table.setItem(row_index, 1, QTableWidgetItem(title))
                                self.table.setItem(row_index, 2, QTableWidgetItem(album))
                                if overrides.get("artist"):
                                    self.table.setItem(row_index, 3, self.make_disambiguated_cell(artist, artist, overrides.get("artist")))
                                else:
                                    self.table.setCellWidget(row_index, 3, LockedCellWidget(artist))
                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)
                            case 7: # stream/artist/album sync
                                self.table.setItem(row_index, 0, index_item)
                                self.table.setItem(row_index, 1, QTableWidgetItem(title))
                                if overrides.get("album"):
                                    self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, album, overrides.get("album")))
                                else:
                                    self.table.setCellWidget(row_index, 2, LockedCellWidget(album))
                                if overrides.get("artist"):
                                    self.table.setItem(row_index, 3, self.make_disambiguated_cell(artist, artist, overrides.get("artist")))
                                else:
                                    self.table.setCellWidget(row_index, 3, LockedCellWidget(artist))
                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)

                            case 9: # song/album sync                               
                                self.table.setItem(row_index, 0, index_item)

                                sync[self.defaults[key]["defaults"]["title"]] = [(row_index, 1), (row_index, 2)]
                                song_color = list(sync).index(self.defaults[key]["defaults"]["title"])
                                
                                if overrides.get("title"):
                                    self.table.setItem(row_index, 1, self.make_disambiguated_cell(title, song_color, overrides.get("title")))
                                else:
                                    self.table.setItem(row_index, 1, self.make_unique_cell(title, song_color))
                                
                                if overrides.get("album"):
                                    self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, song_color, overrides.get("album")))
                                else:
                                    self.table.setItem(row_index, 2, self.make_unique_cell(album, song_color))

                                self.table.setItem(row_index, 3, QTableWidgetItem(artist))
                                self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                                self.table.setCellWidget(row_index, 5, file_browse_widget)

                    case 1: # burnout soundtrack
                        # steal any duplicate strings
                        artist_ptrs = entry.get("ptrs").get("artist")
                        if len(artist_ptrs) > 1:
                            stock[artist] = artist_ptrs[1:]
                            sync[self.defaults[key]["defaults"]["artist"]] = [(row_index, 3)]
                            artist_color = list(sync).index(self.defaults[key]["defaults"]["artist"])
                            artist_item = self.make_unique_cell(artist, artist_color)
                            if overrides.get("artist"):
                                artist_item = self.make_disambiguated_cell(artist, artist_color, overrides.get("artist"))
                            self.table.setItem(row_index, 3, artist_item)
                                
                        elif len(artist_ptrs) == 0:
                            backfill.append([row_index, 3, key, 1])
                        else:
                            self.table.setItem(row_index, 3, QTableWidgetItem(artist))
                        
                        album_ptrs = entry.get("ptrs").get("album")
                        if len(album_ptrs) > 1:
                            stock[album] = album_ptrs[1:]
                            sync[self.defaults[key]["defaults"]["album"]] = [(row_index, 2)]
                            album_color = list(sync).index(self.defaults[key]["defaults"]["album"])
                            self.table.setItem(row_index, 2, self.make_unique_cell(album, album_color))
                            if overrides.get("album"):
                                self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, album_color, overrides.get("album")))
                                
                        elif len(album_ptrs) == 0:
                            backfill.append([row_index, 2, key, 0])
                        else:
                            self.table.setItem(row_index, 2, QTableWidgetItem(album))
                            
                        self.table.setItem(row_index, 0, index_item)
                        self.table.setItem(row_index, 1, QTableWidgetItem(title))
                        # look above for album cell
                        # look above for artist cell
                        self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                        self.table.setCellWidget(row_index, 5, file_browse_widget)  # Ensure source is never None 
                    case 2: # classical soundtrack
                        # steal any duplicate strings
                        artist_ptrs = entry.get("ptrs").get("artist")
                        if len(artist_ptrs) > 1:
                            stock[artist] = artist_ptrs[1:]
                            sync[self.defaults[key]["defaults"]["artist"]] = [(row_index, 3)]
                            artist_color = list(sync).index(self.defaults[key]["defaults"]["artist"])
                            artist_item = self.make_unique_cell(artist, artist_color)
                            if overrides.get("artist"):
                                artist_item = self.make_disambiguated_cell(artist, artist_color, overrides.get("artist"))
                            self.table.setItem(row_index, 3, artist_item)
                                
                        elif len(artist_ptrs) == 0:
                            backfill.append([row_index, 3, key, 3])
                        else:
                            self.table.setItem(row_index, 3, QTableWidgetItem(artist))
                        
                        album_ptrs = entry.get("ptrs").get("album")
                        if len(album_ptrs) > 1:
                            stock[album] = album_ptrs[1:]
                            sync[self.defaults[key]["defaults"]["album"]] = [(row_index, 2)]
                            album_color = list(sync).index(self.defaults[key]["defaults"]["album"])
                            self.table.setItem(row_index, 2, self.make_unique_cell(album, album_color))
                            if overrides.get("album"):
                                self.table.setItem(row_index, 2, self.make_disambiguated_cell(album, album_color, overrides.get("album")))
                                
                        elif len(album_ptrs) == 0:
                            backfill.append([row_index, 2, key, 0])
                        else:
                            self.table.setItem(row_index, 2, QTableWidgetItem(album))

                        self.table.setItem(row_index, 0, index_item)
                        self.table.setItem(row_index, 1, QTableWidgetItem(title))
                        # look above for album cell
                        # look above for artist cell
                        self.table.setCellWidget(row_index, 4, LockedCellWidget(stream))
                        self.table.setCellWidget(row_index, 5, file_browse_widget)  # Ensure source is never None

            # backfill
            for i in backfill:
                column = col_to_key(i[1])
                default_value = self.defaults[i[2]]["defaults"][column]
                sync[default_value].append((i[0], i[1]))
                stock[default_value].pop()
                unique_color = list(sync).index(default_value)
                self.table.setItem(i[0], i[1], self.make_unique_cell(default_value, unique_color))
                if ptrs[i[2]].get("overrides") and ptrs[i[2]]["overrides"].get(column):
                    self.table.setItem(i[0], i[1], self.make_disambiguated_cell(default_value, unique_color, ptrs[i[2]]["overrides"].get(column)))   

            # populate table sync
            for k in sync.keys():
                self.synced_cells.append(sync[k])
            
            # fix column sizes
            self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
            self.table.setColumnWidth(0, 30)  # Set to 30 pixels wide

            for col in range(1, self.table.columnCount()):
                self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Stretch)

            self.changes = False
            self.update_window_title()

            # this is null on first run
            if isinstance(self.actions, QFrame):
                self.handle_selection_changed()
        
        except FileNotFoundError:
            QMessageBox.critical(self, "Critical Error", f"Fill Error: Pointers file \"{Platform.pointer_cache_path(str(self.get_ptrs_hash()))}\" not found. Try pressing Reset.")
        except json.JSONDecodeError:
            QMessageBox.critical(self, "Critical Error", f"Fill Error: Invalid JSON in \"{Platform.pointer_cache_path(str(self.get_ptrs_hash()))}\". Try pressing Reset.")
        except Exception as e:
            QMessageBox.critical(self, "Critical Error", f"Fill Error: {e}")
    
    def load_file(self):
        # get data from file
        try:
            self.settings = self.load_settings()
            # Load JSON data
            if (self.file):
                with open(self.file, "r") as file:
                    st = json.load(file)

                # Edit table
                for (key, entry) in st.items():
                    row_index = list(self.defaults.keys()).index(key)
                    self.set_table_row(row_index, entry)
                    # Hack to handle zip source paths
                    if "zip" in entry.keys():
                        zip_ref = entry.get("zip", "")
                        try:
                            zip_ref = str(resolve_soundtrack_source(zip_ref))
                        except ValueError:
                            zip_ref = zip_ref.replace("\\", "/")
                        self.table.cellWidget(row_index, 5).setText(zip_ref)
            
        except FileNotFoundError:
            QMessageBox.critical(self, "Critical Error", f"Load Error: Pointers file \"{self.file}\" not found.")
        except json.JSONDecodeError:
            QMessageBox.critical(self, "Critical Error", f"Load Error: Invalid JSON in \"{self.file}\".")
        except Exception as e:
            QMessageBox.critical(self, "Critical Error", f"Load Error: {e}")
    
    def write_file(self, export=False, target_file=None):
        output_path = target_file if target_file else self.file
        output_path = self.validate_path(output_path, "Soundtrack file", extensions=(".soundtrack",))
        if not output_path:
            return False

        rows = self.table.rowCount()

        out = {}
        for r in range(rows):
            save = False
            default = self.defaults[list(self.defaults.keys())[r]]
            row_data = self.get_table_row(r)
            source_path = (row_data.get("source", "") or "").strip()
            row_data["source"] = source_path
            
            for key, value in row_data["strings"].items():
                if value != default["defaults"][key]:
                    save = True

            # Keep rows with custom source files even when metadata still matches defaults.
            if source_path:
                save = True

            if export:
                # convert source to relative path at "zip" if exporting
                if source_path:
                    row_data["zip"] = (
                        f"soundtracks/{os.path.splitext(os.path.basename(output_path))[0]}/"
                        f"{os.path.basename(source_path)}"
                    )
            
            if save:
                out[list(self.defaults.keys())[r]] = row_data
        
        try:
            with open(output_path, "w", encoding="utf-8") as file:
                json.dump(out, file, indent=2)
            return True
        except OSError as e:
            detail, _ = Platform.describe_os_error(e, "Save")
            QMessageBox.critical(
                self,
                "Save Failed",
                f"Could not save soundtrack changes.\n\nPath:\n{output_path}\n\n{detail}",
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                "Save Failed",
                f"Could not save soundtrack changes.\n\nPath:\n{output_path}\n\nReason: {e}",
            )
        return False
    
    def make_unique_cell(self, text, color) -> QTableWidgetItem:
        colors = [
            "#A8E6A1",  # pastel forest green (replacing pastel red)
            "#FFDFBA",  # pastel orange
            "#FFFFBA",  # pastel yellow
            "#BAFFC9",  # pastel green
            "#BAE1FF",  # pastel blue
            "#E3BAFF",  # pastel purple
            "#FFCCE5",  # pastel pink
            "#CCFFEE",  # mint
            "#FFD0AA",  # pastel peach
            "#FFF0BA",  # light gold
            "#FFD1DC",  # cotton candy pink
            "#C5E1A5",  # light lime
            "#F8BBD0",  # light rose
            "#D1C4E9",  # lavender
            "#B3E5FC"   # baby blue
        ]

        widget = QTableWidgetItem(text)
        if isinstance(color, int):
            widget.setBackground(QBrush(QColor(colors[color])))
        else:
            widget.setBackground(color)
        widget.last_text = text
        return widget
    
    def make_disambiguated_cell(self, text, prev_color, override) -> QTableWidgetItem:
        widget = QTableWidgetItem(QIcon(resource_path("media/star.png")), text)
        widget.disambiguated = True
        widget.last_text = text
        widget.prev_color = prev_color
        widget.setToolTip(str(override))
        return widget

    def handle_item_changed(self, changed_item: QTableWidgetItem):
        row = changed_item.row()
        col = changed_item.column()
        text = changed_item.text()
        
        text_changed = text != getattr(changed_item, "last_text", None)
        changed_item.last_text = text

        # handle synced cells
        for group in self.synced_cells:
            if (row, col) in group and not hasattr(self.get_item_or_cellwidget(row, col), "disambiguated"):
                for (r, c) in group:
                    if (r, c) != (row, col) and not hasattr(self.get_item_or_cellwidget(r, c), "disambiguated"):
                        other = self.get_item_or_cellwidget(r, c)
                        if other.text() != text:
                            text_changed = True  # syncing rewrote another cell's text
                            other.setText(text)
                break  # Only one group per cell

        if text_changed:
            self.changes = True
            self.update_window_title()

    def handle_source_changed(self, _text):
        self.changes = True
        self.update_window_title()

    def handle_selection_changed(self):
        selected = self.table.selectedIndexes()
        # handle selection and de-selection of cellwidgets with a full table sweep
        for row in range(self.table.rowCount()):
            for col in range(self.table.columnCount()):
                widget = self.table.cellWidget(row, col)
                if isinstance(widget, LockedCellWidget):
                    if any(index.row() == row and index.column() == col for index in selected):
                        widget.setSelected(True)
                    else:
                        widget.setSelected(False)
        # show/hide disambiguate button if actions pane is open
        if self.actions:
            self.disambiguate_btn.hide()
            self.undisambiguate_btn.hide()
            if len(selected) == 1:
                cell = selected[0]
                if self.is_disambiguatable(cell):
                    self.disambiguate_btn.show()
                if hasattr(self.get_item_or_cellwidget(cell.row(), cell.column()), "disambiguated"):
                    self.undisambiguate_btn.show()

    def is_disambiguatable(self, cell):
        row = cell.row()
        col = cell.column()
        key = list(self.defaults.keys())[row]
        match self.defaults[key]["type"]:
            case 0: # regular soundtrack
                match self.defaults[key]["lock"]:
                    case 1:
                        if col == 2:
                            return True
                    case 3:
                        if col == 2 or col == 3:
                            return True
                    case 6:
                        if col == 3:
                            return True
                    case 7:
                        if col == 2 or col == 3:
                            return True
                    case 9:
                        if col == 1 or col == 2:
                            return True
            case 1: # burnout soundtrack
                if col == 2 or col == 3:
                    return True
            case 2: # classical soundtrack
                if col == 2:
                    return True
                elif col == 3:
                    if self.defaults[key]["lock"] == 1:
                        return True


    def create_actions(self):
        actions_frame = QFrame()
        actions_frame.setFrameStyle(QFrame.StyledPanel)
        actions_layout = QVBoxLayout(actions_frame)

        # Song manipulation actions
        move_up_btn = QPushButton(self.action_move_up.text())
        move_up_btn.setStyleSheet("text-align: left;")
        move_up_btn.setIcon(self.action_move_up.icon())
        move_up_btn.clicked.connect(self.action_move_up.trigger)

        move_down_btn = QPushButton(self.action_move_down.text())
        move_down_btn.setStyleSheet("text-align: left;")
        move_down_btn.setIcon(self.action_move_down.icon())
        move_down_btn.clicked.connect(self.action_move_down.trigger)
        
        # File operations
        reset_btn = QPushButton("Reset Song to Default")
        reset_btn.setStyleSheet("text-align: left;")
        reset_btn.setIcon(self.style().standardIcon(QStyle.SP_BrowserReload))
        reset_btn.clicked.connect(self.reset_song)

        # File operations
        clear_btn = QPushButton("Clear Song")
        clear_btn.setStyleSheet("text-align: left;")
        clear_btn.setIcon(self.style().standardIcon(QStyle.SP_TrashIcon))
        clear_btn.clicked.connect(self.clear_song)

        insert_btn = QPushButton("Insert New Song")
        insert_btn.setStyleSheet("text-align: left;")
        insert_btn.setIcon(QIcon(QPixmap(resource_path("media/plus.png")).scaled(16, 16, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        insert_btn.clicked.connect(self.insert_song)

        # Horizontal rule separator
        separator = QFrame()
        separator.setFrameShape(QFrame.HLine)
        separator.setFrameShadow(QFrame.Sunken)

        # Disambiguation
        self.disambiguate_btn = QPushButton("Disambiguate Cell")
        self.disambiguate_btn.setStyleSheet("text-align: left;")
        self.disambiguate_btn.setIcon(self.style().standardIcon(QStyle.SP_DialogHelpButton))
        self.disambiguate_btn.clicked.connect(self.disambiguate_cell)
        self.disambiguate_btn.hide()

        self.undisambiguate_btn = QPushButton("Un-disambiguate Cell")
        self.undisambiguate_btn.setStyleSheet("text-align: left;")
        self.undisambiguate_btn.setIcon(self.style().standardIcon(QStyle.SP_LineEditClearButton))
        self.undisambiguate_btn.clicked.connect(self.undisambiguate_cell)
        self.undisambiguate_btn.hide()
        
        # Add to layout
        actions_layout.addWidget(move_up_btn)
        actions_layout.addWidget(move_down_btn)
        actions_layout.addWidget(insert_btn)
        actions_layout.addWidget(reset_btn)
        actions_layout.addWidget(clear_btn)
        actions_layout.addWidget(separator)
        actions_layout.addWidget(self.disambiguate_btn)
        actions_layout.addWidget(self.undisambiguate_btn)
        actions_layout.addStretch()  # Push buttons to top
        
        self.actions = actions_frame
    
    # Toolbar action methods
    def new_file(self):
        print("New file action triggered")
        if not self.confirm_discard_changes("creating a new soundtrack"):
            return
        self.file = None
        self.load_data()
        self.changes = False
        self.update_window_title()
        self.update_toolbar()
        
    def open_file(self):
        print("Load file action triggered")
        if not self.confirm_discard_changes("opening another file"):
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open File",
            self.get_last_dir(),
            "Soundtrack or Zip Files (*.soundtrack *.zip)"
        )
        if not file_path:
            return
        file_path = self.validate_path(file_path, "Selected file", extensions=(".soundtrack", ".zip"))
        if not file_path:
            return

        self.save_last_dir(file_path)

        if file_path.lower().endswith(".zip"):
            self.progress = ProgressWidget("Opening...")
            self.progress.show()
            self.progress.set_progress(100, "Opening zip file...")
            soundtracks_dir = Platform.soundtracks_dir()
            zip_name = os.path.splitext(os.path.basename(file_path))[0]
            final_dir = soundtracks_dir / zip_name
            temp_dir = None
            soundtrack_member = None

            try:
                with zipfile.ZipFile(file_path, "r") as z:
                    raw_members = [name for name in z.namelist() if not name.endswith("/")]
                    zip_entries = []
                    for member in raw_members:
                        try:
                            zip_entries.append(normalize_zip_member(member))
                        except ValueError as exc:
                            QMessageBox.critical(
                                self,
                                "Unsafe Zip Archive",
                                f"Error: \"{os.path.basename(file_path)}\" contains an unsafe member.\n\n{exc}",
                            )
                            return
                    candidates = [
                        name for name in zip_entries
                        if "/" not in name and name.lower().endswith(".soundtrack")
                    ]

                    if not candidates:
                        QMessageBox.critical(self, "Unable to open zip file", f"Error: \"{os.path.basename(file_path)}\" does not contain a valid .soundtrack file.")
                        print("Zip doesn't contain a .soundtrack file in root directory")
                        return

                    soundtrack_member = candidates[0]

                    Platform.ensure_dir(soundtracks_dir)
                    temp_dir = tempfile.mkdtemp(prefix=f".import_{zip_name}_", dir=str(soundtracks_dir))
                    z.extractall(temp_dir)

                if os.path.isdir(final_dir):
                    shutil.rmtree(final_dir, ignore_errors=True)

                os.replace(temp_dir, final_dir)
                self.file = str(final_dir / soundtrack_member)

            except zipfile.BadZipFile:
                if temp_dir and os.path.isdir(temp_dir):
                    shutil.rmtree(temp_dir, ignore_errors=True)
                QMessageBox.critical(self, "Unable to open zip file", f"Error: \"{os.path.basename(file_path)}\" is not a valid zip archive.")
                return
            except Exception as e:
                if temp_dir and os.path.isdir(temp_dir):
                    shutil.rmtree(temp_dir, ignore_errors=True)
                QMessageBox.critical(self, "Unable to open zip file", f"Error while reading \"{os.path.basename(file_path)}\": {e}")
                return
            finally:
                self.progress.close()

        else:
            self.file = file_path

        self.load_data()
        self.load_file()
        self.changes = False
        self.update_window_title()
        self.update_toolbar()
        self.write_settings()
        print(self.file)
        
    def save_file(self):
        print("Save file action triggered")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save File As",
            self.file if self.file else (self.get_last_dir() or "./"),
            "Soundtrack Files (*.soundtrack)"
        )
        if not file_path:
            print("Save As... canceled")
            return False

        if not file_path.lower().endswith(".soundtrack"):
            file_path += ".soundtrack"

        file_path = self.validate_path(file_path, "Soundtrack file", extensions=(".soundtrack",))
        if not file_path:
            return False

        self.file = file_path
        print(file_path)
        if not self.write_file(target_file=self.file):
            return False

        self.save_last_dir(file_path)
        self.changes = False
        self.update_window_title()
        return True
        
    def export_file(self):
        print("Export file action triggered")

        # validate files ahead of time
        rows = self.table.rowCount()
        for r in range(rows):
            source = self.table.cellWidget(r, 5).text()
            if source:
                if not self.validate_file(source, r):
                    return
        # we're good to export, open save dialog
        if self.file:
            default_export = os.path.splitext(self.file)[0] + ".zip"
        else:
            default_export = self.get_last_dir() or "./"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export File To",
            default_export,
            "Zip Files (*.zip)"
        )
        if not file_path:
            print("Export canceled")
            return False

        if not file_path.lower().endswith(".zip"):
            file_path += ".zip"

        file_path = self.validate_path(file_path, "Export file", extensions=(".zip",))
        if not file_path:
            return False

        self.save_last_dir(file_path)

        # save temp soundtrack file
        work_dir = Platform.work_dir()
        Platform.ensure_dir(work_dir)
        temp_soundtrack = str(work_dir / (os.path.splitext(os.path.basename(file_path))[0] + ".soundtrack"))
        print(temp_soundtrack)
        if not self.write_file(export=True, target_file=temp_soundtrack):
            return False

        print("Creating archive at", file_path)

        self.thread = QThread()
        self.worker = ExportWorker(self.settings, temp_soundtrack, file_path)
        self.worker.moveToThread(self.thread)

        self.progress = ProgressWidget("Exporting Soundtrack...")
        self.progress.worker_thread = self.thread
        self.progress.show()

        # Connect signals
        self.thread.started.connect(self.worker.run)
        self.worker.progress_changed.connect(self.progress.set_progress)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.progress.close)
        self.thread.finished.connect(self.thread.deleteLater)
        self.worker.error.connect(self.handle_export_exception)
        self.thread.start()

    def handle_apply_exception(self, e):
        self.handle_worker_exception("Apply", e)

    def handle_unapply_exception(self, e):
        self.handle_worker_exception("Unapply", e)

    def handle_load_exception(self, e):
        self.handle_worker_exception("Load", e)

    def handle_export_exception(self, e):
        self.handle_worker_exception("Export", e)
    
    def handle_worker_exception(self, type, e):
        if isinstance(e, OSError):
            msg, show_path_tip = Platform.describe_os_error(e, type)
        else:
            msg = f"{type} Error: {e}"
            show_path_tip = True

        if show_path_tip:
            msg += (
                "\n\nTip: keep file names short, and only use letters, numbers, spaces, "
                "dashes, underscores, periods, and parentheses."
            )

        QMessageBox.critical(
            self,
            "Critical Error",
            msg,
        )
        
    def apply_action(self):
        print("Apply action triggered")
        if self.changes:
            msg = QMessageBox()
            msg.setWindowTitle("Unsaved Changes")
            msg.setText("Save changes before applying soundtrack?")
            msg.setInformativeText("Apply will be canceled if you do not save.")
            msg.setStandardButtons(QMessageBox.Save | QMessageBox.Cancel)
            msg.setDefaultButton(QMessageBox.Save)
            msg.setIcon(QMessageBox.Question)
            msg.setWindowIcon(QIcon(resource_path("media/bpss.png")))

            if msg.exec_() != QMessageBox.Save:
                return

            # saves, clears the unsaved flag, and refreshes the window title
            if not self.save_current():
                return

        if not self.file:
            QMessageBox.warning(self, "Missing File", "Save your soundtrack file before applying changes.")
            return

        # make sure all of the files are legit
        rows = self.table.rowCount()
        for r in range(rows):
            source_widget = self.table.cellWidget(r, 5)
            source = source_widget.text() if source_widget else ""
            if source:
                if not self.validate_file(source, r):
                    return

        if not self.confirm_action(
            "Apply Soundtrack",
            "Please make sure Burnout Paradise is closed before applying changes.\n\nContinue?",
        ):
            return
        
        self.thread = QThread()
        pointer_path = str(Platform.pointer_cache_path(str(self.get_ptrs_hash())))
        self.worker = WriteWorker(self.settings, self.file, pointer_path)
        self.worker.moveToThread(self.thread)

        self.progress = ProgressWidget("Applying Soundtrack...")
        self.progress.worker_thread = self.thread
        self.progress.show()

        # Connect signals
        self.thread.started.connect(self.worker.run)
        self.worker.progress_changed.connect(self.progress.set_progress)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.progress.close)
        #self.thread.finished.connect(self.load_file)
        self.thread.finished.connect(self.thread.deleteLater)

        self.worker.error.connect(self.handle_apply_exception)
        
        self.thread.start()

    def validate_file(self, source, r):
        title = self.get_item_or_cellwidget(r, 1).text()
        try:
            resolved_source = resolve_soundtrack_source(source)
        except ValueError as exc:
            QMessageBox.warning(
                self,
                "Invalid Source Path",
                f"Source file for {title} cannot be used on this system.\n\n{exc}",
            )
            return False
        source = self.validate_path(str(resolved_source), f"Source file for {title}", extensions=(".wav", ".mp3", ".aiff"))
        if not source:
            return False

        if not os.path.isfile(source):
            QMessageBox.warning(
                self,
                "Missing File",
                f"Could not find source file for {title}.\n\nPath:\n{source}",
            )
            return False

        if source.lower().endswith('.mp3'):
            # codec check
            try:
                audio = mutagen.File(source)
            except Exception as e:
                QMessageBox.warning(self, "Codec Check Failed", f"Could not read the MP3 codec for {title}.\n\nReason: {e}")
                return False
            if audio is None:
                QMessageBox.warning(self, "Codec Check Failed", f"Could not read audio metadata for {title}.")
                return False
            if audio.__class__.__name__ == "MP4":
                QMessageBox.warning(self, "Unsupported Codec", f"The source file for {title} uses an unsupported codec (mp4a). Please use mpga or convert it to WAV/AIFF.")
                return False
             
        return True

    def unapply_action(self):
        print("Unapply action triggered")

        if not self.confirm_action(
            "Restore Default Soundtrack",
            "This will restore the game's original soundtrack, replacing any soundtrack you've applied. Continue?",
        ):
            return

        self.thread = QThread()
        self.worker = ResetWorker(self.settings)
        self.worker.moveToThread(self.thread)

        self.progress = ProgressWidget("Reverting Changes...")
        self.progress.worker_thread = self.thread
        self.progress.show()

        # Connect signals
        self.thread.started.connect(self.worker.run)
        self.worker.progress_changed.connect(self.progress.set_progress)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.progress.close)
        self.thread.finished.connect(self.thread.deleteLater)

        self.worker.error.connect(self.handle_unapply_exception)

        self.thread.start()
        
    def reset_action(self):
        print("Reset action triggered")
        if self.changes:
            # Create the message box
            msg = QMessageBox()
            msg.setWindowTitle("Reset Soundtrack")
            text = "Are you sure you want to reset to file?" if self.file else "Are you sure you want to reset to defaults?"
            msg.setText(text)
            msg.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
            msg.setIcon(QMessageBox.Question)
            msg.setWindowIcon(QIcon(resource_path("media/bpss.png")))

            # Show the message box and capture the response
            result = msg.exec_()

            if result != QMessageBox.Ok:
                return
            
        self.load_data()
        if self.file:
            self.load_file()
        self.changes = False
        self.update_window_title()

    def toggle_actions(self):
        print("Toggle actions pane")
        if self.actions:
            self.layout.removeWidget(self.actions)
            self.actions.hide()
            self.actions = None
            self.settings["actions"] = False
            self.write_settings()
            self.actions_action.setChecked(False)
        else:
            self.create_actions()
            self.layout.addWidget(self.actions, 1)
            self.settings["actions"] = True
            self.write_settings()
            self.actions_action.setChecked(True)
            self.handle_selection_changed()

    def show_settings(self):
        print("Settings action triggered")
        prev_settings = dict(self.settings)
        prev_hash = self.get_ptrs_hash()
        prev_mod = self.settings.get("mod", False)
        dialog = SettingsDialog()
        if dialog.exec_():
            print("Settings updated")
            self.settings = self.load_settings()
            if self.get_ptrs_hash() != prev_hash or prev_mod != self.settings.get("mod", False):
                if not self.confirm_discard_changes("applying the new settings"):
                    print("Unsaved changes dialog canceled, restoring previous settings")
                    self.settings = prev_settings
                    self.write_settings()
                    return
                key = str(self.get_ptrs_hash())
                Platform.migrate_legacy_pointer(key)
                filename = Platform.pointer_cache_path(key)
                if os.path.isfile(filename):
                    self.refill_and_reload()
                else:
                    self.start_pointer_scan(str(filename), self.refill_and_reload)
        else:
            print("Settings canceled")
        
    def show_about(self):
        print("About action triggered")
        dialog = AboutDialog(self.get_ptrs_hash())
        if dialog.exec_():
            print("Showing About")

    def move_song_up(self):
        self.move_song(down=False)

    def move_song_down(self):
        self.move_song(down=True)
    
    def move_song(self, down):
        print("Move song down action triggered")
        row = self.table.currentRow()
        col = self.table.currentColumn()
        if row < 0 or col < 0 or self.table.rowCount() == 0:
            return  # nothing selected
        
        is_restricted = (
            "BurnoutPR" in self.settings.get("game", "") 
            and not self.settings.get("mod", False)
        )
        if is_restricted and row in (24, 25):
            return

        next_row = (row + 1) % self.table.rowCount() if down else (row - 1) % self.table.rowCount()
        if is_restricted and next_row in (24, 25):
            next_row = 26 if down else 23

        row_data = self.get_table_row(row, inner=True)
        below_data = self.get_table_row(next_row, inner=True)
        print(str(below_data))

        self.set_table_row(row, below_data, inner=True)
        self.set_table_row(next_row, row_data, inner=True)

        index = self.table.model().index(next_row, col)
        
        self.table.setCurrentIndex(index)
        self.table.selectionModel().select(index, QItemSelectionModel.ClearAndSelect)


    def insert_song(self):
        print("Insert blank song action triggered")
        row = self.table.currentRow()
        col = self.table.currentColumn()
        if row < 0 or col < 0:
            return  # nothing selected
        scroll = self.table.verticalScrollBar().value()
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)

        row = self.table.currentRow()
        col = self.table.currentColumn()
        self.set_table_row(self.table.rowCount() - 1, BLANK_ROW, inner=True)
        for i in range(self.table.rowCount() - 2, row, -1):
            self.table.setCurrentCell(i, col)
            self.move_song(down=True)
        self.table.setCurrentCell(row + 1, col)

        self.changes = True
        self.table.blockSignals(False)
        self.table.setUpdatesEnabled(True)
        self.table.verticalScrollBar().setValue(scroll)

    def reset_song(self):
        print("Reset song action triggered")
        row = self.table.currentRow()
        if row < 0:
            return  # nothing selected
        if not self.get_ptrs_hash():
            return
        key = str(self.get_ptrs_hash())
        Platform.migrate_legacy_pointer(key)
        filename = Platform.pointer_cache_path(key)
        with open(filename, "r", encoding="utf-8") as file:
            ptrs = json.load(file)
        key = list(ptrs)[row]
        self.set_table_row(row, ptrs[key], inner=True)
        
    def clear_song(self):
        print("Delete song action triggered")
        row = self.table.currentRow()
        if row < 0:
            return  # nothing selected
        self.set_table_row(row, BLANK_ROW, inner=True)

    def play_song(self):
        print("Play song action triggered")

    def disambiguate_cell(self):
        print("Disambiguating cell")

        selected = self.table.selectedIndexes()[0]
        key = list(self.defaults.keys())[selected.row()]
        row = selected.row()
        col = selected.column()

        cell = self.get_item_or_cellwidget(row, col)

        if isinstance(cell, LockedCellWidget) and self.settings["warn"]:
            msg = QMessageBox()
            msg.setWindowTitle("Warning")
            msg.setText("Disambiguating a locked cell can lead to crashes when viewing or playing the associated song. Would you like to continue?")
            msg.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
            msg.setIcon(QMessageBox.Warning)
            msg.setWindowIcon(QIcon(resource_path("media/bpss.png")))

            # Show the message box and capture the response
            result = msg.exec_()

            if result != QMessageBox.Ok:
                return

        dialog = DisambiguateDialog(self.get_ptrs_hash(), key, col)
        if dialog.exec_():
            print("Disambiguation submitted")
            # remove cell color, add disambiguated tag, replace cell widget
            if hasattr(cell, "disambiguated") and cell.disambiguated:
                # already disambiguated, just update override tooltip
                cell.setToolTip(str(dialog.selected_option()))
            elif isinstance(cell, LockedCellWidget):
                cell = self.table.cellWidget(row, col)
                self.table.setItem(row, col, self.make_disambiguated_cell(cell.text(), cell.text(), dialog.selected_option()))
                self.table.setCellWidget(row, col, None)
            else:
                self.table.setItem(row, col, self.make_disambiguated_cell(cell.text(), cell.background(), dialog.selected_option()))
            # reveal Un-disambiguate button
            self.undisambiguate_btn.show()
        else:
            print("Disambiguation canceled")

    def undisambiguate_cell(self):
        print("Undisambiguating cell")
        selected = self.table.selectedIndexes()[0]
        key = list(self.defaults.keys())[selected.row()]

        # remove entry from the overrides object
        try:
            ptr_key = str(self.get_ptrs_hash())
            Platform.migrate_legacy_pointer(ptr_key)
            filename = Platform.pointer_cache_path(ptr_key)
            if os.path.isfile(filename):
                with open(filename, "r", encoding="utf-8") as file:
                    ptrs = json.load(file)
                del ptrs[key]["overrides"][col_to_key(selected.column())]
                if len(ptrs[key]["overrides"]) == 0:
                    del ptrs[key]["overrides"]
                Platform.atomic_write_json(filename, ptrs, indent=2)

        except FileNotFoundError:
            QMessageBox.critical(self, "Critical Error", f"Undisambiguate Error: Pointers file \"{Platform.pointer_cache_path(str(self.get_ptrs_hash()))}\" not found. Try pressing Reset.")
        except json.JSONDecodeError:
            QMessageBox.critical(self, "Critical Error", f"Undisambiguate Error: Invalid JSON in \"{Platform.pointer_cache_path(str(self.get_ptrs_hash()))}\". Try pressing Reset.")
        except Exception as e:
            QMessageBox.critical(self, "Critical Error", f"Undisambiguate Error: {e}")
        # revert cell to previous state
        # test for locked cell via jank method
        cell = self.table.item(selected.row(), selected.column())
        if isinstance(cell.prev_color, QBrush) or isinstance(cell.prev_color, int):
            self.table.setItem(selected.row(), selected.column(), self.make_unique_cell(cell.text(), cell.prev_color))
        else:
            self.table.setItem(selected.row(), selected.column(), None)
            self.table.setCellWidget(selected.row(), selected.column(), LockedCellWidget(cell.prev_color))
        self.undisambiguate_btn.hide()
    
    def get_item_or_cellwidget(self, row, col):
        item = self.table.item(row, col)
        if item is not None:
            return item
        return self.table.cellWidget(row, col)

    def get_cell_text(self, row, col):
        cell = self.get_item_or_cellwidget(row, col)
        if cell is None:
            return ""
        if hasattr(cell, "text"):
            return cell.text()
        return ""
    
    def get_table_row(self, ind, inner=False):
        print("Getting table row " + str(ind))
        row_data = {}
        default = self.defaults[list(self.defaults.keys())[ind]]
        row_data["strings"] = {
            "title": self.get_cell_text(ind, 1),
            "album": self.get_cell_text(ind, 2),
            "artist": self.get_cell_text(ind, 3),
            "stream": self.get_cell_text(ind, 4)
        }
        row_data["source"] = self.get_cell_text(ind, 5)

        match default["type"]:
            case 0: # regular soundtrack
                match default["lock"]:
                    case 1: # no album (FRICTION)
                        cell = self.get_item_or_cellwidget(ind, 2)
                        if inner and cell is not None and hasattr(cell, "innerText"):
                            row_data["strings"]["album"] = cell.innerText
                    case 3: # artist/album sync
                        cell = self.get_item_or_cellwidget(ind, 2)
                        if inner and cell is not None and hasattr(cell, "innerText"):
                            row_data["strings"]["album"] = cell.innerText
                    case 6: # stream/artist sync
                        cell = self.get_item_or_cellwidget(ind, 3)
                        if inner and cell is not None and hasattr(cell, "innerText"):
                            row_data["strings"]["artist"] = cell.innerText
                    case 7: # stream/artist/album sync
                        album_cell = self.get_item_or_cellwidget(ind, 2)
                        artist_cell = self.get_item_or_cellwidget(ind, 3)
                        if inner and album_cell is not None and hasattr(album_cell, "innerText"):
                            row_data["strings"]["album"] = album_cell.innerText
                        if inner and artist_cell is not None and hasattr(artist_cell, "innerText"):
                            row_data["strings"]["artist"] = artist_cell.innerText
                    case 9: # song/album sync
                        title_cell = self.get_item_or_cellwidget(ind, 1)
                        album_cell = self.get_item_or_cellwidget(ind, 2)
                        if inner and title_cell is not None and hasattr(title_cell, "innerText"):
                            row_data["strings"]["title"] = title_cell.innerText
                        if inner and album_cell is not None and hasattr(album_cell, "innerText"):
                            row_data["strings"]["album"] = album_cell.innerText
            case 1 | 2:
                pass
        
        return row_data

    def set_table_row(self, ind, row, inner=False):
        print("Setting table row " + str(ind))
        strings = row.get("strings", "")
        title = strings.get("title", "")
        album = strings.get("album", "")
        artist = strings.get("artist", "")
        stream = strings.get("stream", "")
        
        # Get source and file
        source = row.get("source", "")

        key = list(self.defaults.keys())[ind]

        print(title)

        if not inner:
            self.table.cellWidget(ind, 4).setText(stream)

        # Apply soundtrack content
        match self.defaults[key]["type"]:
            case 0: # regular soundtrack
                match self.defaults[key]["lock"]:
                    case 0: # no lock
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        self.get_item_or_cellwidget(ind, 2).setText(album)
                        self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
                    case 1: # no album (FRICTION)
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        if inner:
                            self.get_item_or_cellwidget(ind, 2).innerText = album
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                        else:
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                        self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
                    case 3: # artist/album sync
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        if inner:
                            self.get_item_or_cellwidget(ind, 2).innerText = album
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                        else:
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                        self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
                    case 6: # stream/artist sync
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        self.get_item_or_cellwidget(ind, 2).setText(album)
                        if inner:
                            if hasattr(self.get_item_or_cellwidget(ind, 3), "disambiguated"):
                                self.get_item_or_cellwidget(ind, 3).setText(artist)
                            else:
                                self.get_item_or_cellwidget(ind, 3).innerText = artist
                        else:
                            self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
                    case 7: # stream/artist/album sync
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        if inner:
                            if hasattr(self.get_item_or_cellwidget(ind, 2), "disambiguated"):
                                self.get_item_or_cellwidget(ind, 2).setText(album)
                            else:
                                self.get_item_or_cellwidget(ind, 2).innerText = album
                            if hasattr(self.get_item_or_cellwidget(ind, 3), "disambiguated"):
                                self.get_item_or_cellwidget(ind, 3).setText(artist)
                            else:
                                self.get_item_or_cellwidget(ind, 3).innerText = artist
                        else:
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                            self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
                    case 9: # song/album sync
                        if inner:
                            self.get_item_or_cellwidget(ind, 2).innerText = album
                            self.get_item_or_cellwidget(ind, 2).setText(album)
                        else:
                            self.get_item_or_cellwidget(ind, 2).setText(album) # do it out of order so events propagate and prioritize title
                        self.get_item_or_cellwidget(ind, 1).setText(title)
                        self.get_item_or_cellwidget(ind, 3).setText(artist)
                        self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None

            case 1: # burnout soundtrack
                self.get_item_or_cellwidget(ind, 1).setText(title)
                self.get_item_or_cellwidget(ind, 2).setText(album)
                self.get_item_or_cellwidget(ind, 3).setText(artist)
                self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None
            case 2: # classical soundtrack
                self.get_item_or_cellwidget(ind, 1).setText(title)
                self.get_item_or_cellwidget(ind, 2).setText(album)
                self.get_item_or_cellwidget(ind, 3).setText(artist)
                self.get_item_or_cellwidget(ind, 5).setText(source or "")  # Ensure source is never None

if __name__ == "__main__":
    app = QApplication(sys.argv)
    viewer = SoundtrackViewer()
    viewer.show()
    sys.exit(app.exec_())
