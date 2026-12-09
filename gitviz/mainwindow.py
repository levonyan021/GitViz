"""Main window of GitViz."""
from __future__ import annotations

import html
import json
import os
import time
import zlib
from datetime import datetime

from PySide6.QtCore import QLocale, QObject, QRunnable, QSettings, QSize, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import (
    QAction, QActionGroup, QBrush, QColor, QFont, QGuiApplication, QIcon, QKeySequence, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSplitter, QTabWidget, QTextEdit, QToolBar, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .gitcore import FileChange, Git, GitError
from . import i18n
from .graph import layout
from .i18n import tr
from .widgets import LANE_COLORS, STATUS_COLORS, DiffView, GraphView


def project_color(path: str) -> str:
    """Stable accent color per project."""
    return LANE_COLORS[zlib.crc32(os.path.normcase(path).encode()) % len(LANE_COLORS)]


def color_icon(color: str) -> QIcon:
    pm = QPixmap(14, 14)
    pm.fill(QColor(color))
    return QIcon(pm)

LOG_LIMIT = 5000
MAX_RECENT = 10


class _Signals(QObject):
    done = Signal(object, object, object)  # task, result, error


class Task(QRunnable):
    """Runs fn() in the thread pool; result is delivered on the GUI thread."""

    def __init__(self, fn, on_ok, on_err):
        super().__init__()
        self.fn, self.on_ok, self.on_err = fn, on_ok, on_err
        self.signals = _Signals()
        self.setAutoDelete(False)

    def run(self) -> None:
        try:
            try:
                res = self.fn()
            except Exception as exc:  # noqa: BLE001 - everything is reported to the user
                self.signals.done.emit(self, None, exc)
            else:
                self.signals.done.emit(self, res, None)
        except RuntimeError:
            pass  # window was closed while the task was still running


class MainWindow(QMainWindow):
    def __init__(self, initial_path: str | None = None):
        super().__init__()
        self.settings = QSettings("GitViz", "GitViz")
        code = self.settings.value("language")
        if code not in ("ru", "en"):  # first run: follow the system language
            code = "ru" if QLocale.system().language() == QLocale.Language.Russian else "en"
        i18n.set_lang(code)
        self.git: Git | None = None
        self._gen = 0
        self._tasks: set[Task] = set()
        self._running = 0
        self._mutating = False
        self._last_refresh = 0.0
        self._select_head_after_load = False
        self._current_commit: str | None = None
        self._filling = False
        self._proj_status: dict = {}
        self._drafts: dict[str, tuple[str, bool, int]] = {}  # per-project UI state
        self.pool = QThreadPool.globalInstance()

        self.setWindowTitle("GitViz")
        self.resize(1500, 900)
        self._build_ui()
        self._build_toolbar()
        self._build_menu()
        self._fill_projects()
        geo = self.settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        QApplication.instance().applicationStateChanged.connect(self._on_app_state)
        self._set_repo_actions(False)

        path = initial_path or self.settings.value("last_repo")
        if path and os.path.isdir(path):
            self.open_repo(path, silent=True)

    # ================================================================== UI
    def _build_ui(self) -> None:
        # --- sidebar
        self.sidebar = QTreeWidget()
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setMinimumWidth(220)
        self.sidebar.itemClicked.connect(self._sidebar_clicked)
        self.sidebar.itemDoubleClicked.connect(self._sidebar_double_clicked)
        self.sidebar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self._sidebar_menu)

        # --- history tab
        self.graph = GraphView()
        self.graph.commit_selected.connect(self._on_commit_selected)
        self.graph.context_requested.connect(self._commit_menu)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Поиск по описанию, автору или хэшу — Enter: следующий результат"))
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self._search_next)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.search)
        tl.addWidget(self.graph)

        self.commit_info = QTextEdit()
        self.commit_info.setReadOnly(True)
        self.commit_files = QListWidget()
        self.commit_files.currentItemChanged.connect(self._on_commit_file_selected)
        self.commit_diff = DiffView()
        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self.commit_info)
        left.addWidget(self.commit_files)
        left.setSizes([200, 160])
        bottom = QSplitter(Qt.Orientation.Horizontal)
        bottom.addWidget(left)
        bottom.addWidget(self.commit_diff)
        bottom.setSizes([420, 900])
        history = QSplitter(Qt.Orientation.Vertical)
        history.addWidget(top)
        history.addWidget(bottom)
        history.setSizes([430, 380])

        # --- changes tab
        self.unstaged_list = QListWidget()
        self.staged_list = QListWidget()
        for lst in (self.unstaged_list, self.staged_list):
            lst.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
            lst.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.unstaged_list.itemSelectionChanged.connect(lambda: self._on_file_selection(False))
        self.staged_list.itemSelectionChanged.connect(lambda: self._on_file_selection(True))
        self.unstaged_list.itemDoubleClicked.connect(lambda _i: self.stage_selected())
        self.staged_list.itemDoubleClicked.connect(lambda _i: self.unstage_selected())
        self.unstaged_list.customContextMenuRequested.connect(self._unstaged_menu)

        self.btn_stage = QPushButton(tr("Добавить выбранные"))
        self.btn_stage_all = QPushButton(tr("Добавить все"))
        self.btn_unstage = QPushButton(tr("Убрать выбранные"))
        self.btn_unstage_all = QPushButton(tr("Убрать все"))
        self.btn_stage.clicked.connect(self.stage_selected)
        self.btn_stage_all.clicked.connect(self.stage_all)
        self.btn_unstage.clicked.connect(self.unstage_selected)
        self.btn_unstage_all.clicked.connect(self.unstage_all)

        self.unstaged_title = QLabel(tr("Изменения (не в индексе)"))
        self.staged_title = QLabel(tr("Готово к коммиту (staged)"))
        for lbl in (self.unstaged_title, self.staged_title):
            lbl.setStyleSheet("font-weight: bold;")

        def group(title: QLabel, lst: QListWidget, *buttons: QPushButton) -> QWidget:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            head = QHBoxLayout()
            head.addWidget(title)
            head.addStretch(1)
            for b in buttons:
                head.addWidget(b)
            lay.addLayout(head)
            lay.addWidget(lst)
            return w

        self.merge_bar = QWidget()
        mb = QHBoxLayout(self.merge_bar)
        mb.setContentsMargins(0, 0, 0, 0)
        mlabel = QLabel(tr("⚠ Идёт слияние. Разрешите конфликты, добавьте файлы и закоммитьте."))
        mlabel.setStyleSheet("color: #ffb74d;")
        btn_abort = QPushButton(tr("Отменить слияние"))
        btn_abort.clicked.connect(self.abort_merge)
        mb.addWidget(mlabel, 1)
        mb.addWidget(btn_abort)
        self.merge_bar.hide()

        self.msg_edit = QPlainTextEdit()
        self.msg_edit.setPlaceholderText(tr("Сообщение коммита (Ctrl+Enter — закоммитить)"))
        self.msg_edit.setFixedHeight(90)
        self.msg_edit.textChanged.connect(self._update_commit_buttons)
        QShortcut(QKeySequence("Ctrl+Return"), self.msg_edit, activated=self.do_commit,
                  context=Qt.ShortcutContext.WidgetShortcut)
        self.amend = QCheckBox(tr("Исправить предыдущий коммит (amend)"))
        self.amend.toggled.connect(self._on_amend_toggled)
        self.btn_commit = QPushButton(tr("Закоммитить"))
        self.btn_commit_push = QPushButton(tr("Закоммитить и push"))
        self.btn_commit.clicked.connect(lambda: self.do_commit(push=False))
        self.btn_commit_push.clicked.connect(lambda: self.do_commit(push=True))
        self.btn_commit_push.setStyleSheet("font-weight: bold;")
        buttons = QHBoxLayout()
        buttons.addWidget(self.amend)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_commit)
        buttons.addWidget(self.btn_commit_push)
        commit_box = QWidget()
        cl = QVBoxLayout(commit_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self.merge_bar)
        cl.addWidget(self.msg_edit)
        cl.addLayout(buttons)

        lsplit = QSplitter(Qt.Orientation.Vertical)
        lsplit.addWidget(group(self.unstaged_title, self.unstaged_list, self.btn_stage, self.btn_stage_all))
        lsplit.addWidget(group(self.staged_title, self.staged_list, self.btn_unstage, self.btn_unstage_all))
        lsplit.addWidget(commit_box)
        lsplit.setSizes([300, 250, 170])
        lsplit.setChildrenCollapsible(False)

        self.work_diff = DiffView()
        changes = QSplitter(Qt.Orientation.Horizontal)
        changes.addWidget(lsplit)
        changes.addWidget(self.work_diff)
        changes.setSizes([480, 900])

        self.tabs = QTabWidget()
        self.tabs.addTab(history, tr("История и ветки"))
        self.tabs.addTab(changes, tr("Изменения"))

        # --- projects panel (many repositories, one click to switch)
        self.projects = QTreeWidget()
        self.projects.setHeaderHidden(True)
        self.projects.setIndentation(14)
        self.projects.setIconSize(QSize(14, 14))
        self.projects.itemClicked.connect(self._project_selected)
        self.projects.itemExpanded.connect(self._group_toggled)
        self.projects.itemCollapsed.connect(self._group_toggled)
        self.projects.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.projects.customContextMenuRequested.connect(self._project_menu)
        btn_add = QPushButton(tr("＋ Добавить"))
        btn_add.setToolTip(tr("Добавить репозиторий в список"))
        btn_add.clicked.connect(self.choose_repo)
        btn_scan = QPushButton(tr("🔍 Найти в папке"))
        btn_scan.setToolTip(tr("Найти все репозитории внутри выбранной папки"))
        btn_scan.clicked.connect(self.scan_folder)
        proj_head = QHBoxLayout()
        proj_title = QLabel(tr("ПРОЕКТЫ"))
        proj_title.setStyleSheet("font-weight: bold; color: #9e9e9e;")
        proj_head.addWidget(proj_title)
        proj_head.addStretch(1)
        proj_box = QWidget()
        pl = QVBoxLayout(proj_box)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addLayout(proj_head)
        pl.addWidget(self.projects)
        btn_group = QPushButton(tr("📁 Новая группа"))
        btn_group.setToolTip(tr("Создать группу проектов (проекты переносятся правым кликом)"))
        btn_group.clicked.connect(self.new_group)
        row = QHBoxLayout()
        row.addWidget(btn_add)
        row.addWidget(btn_scan)
        pl.addLayout(row)
        pl.addWidget(btn_group)

        side = QSplitter(Qt.Orientation.Vertical)
        side.addWidget(proj_box)
        side.addWidget(self.sidebar)
        side.setSizes([300, 550])

        main = QSplitter(Qt.Orientation.Horizontal)
        main.addWidget(side)
        main.addWidget(self.tabs)
        main.setSizes([260, 1240])
        main.setStretchFactor(1, 1)
        self.setCentralWidget(main)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(120)
        self.progress.setMaximumHeight(12)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self._hint_shown = True
        self.statusBar().showMessage(tr("Откройте репозиторий (Ctrl+O)"))

    def _build_toolbar(self) -> None:
        tb = QToolBar(tr("Главная"))
        tb.setMovable(False)
        self.addToolBar(tb)

        def act(text: str, slot, shortcut: str | None = None, tip: str = "") -> QAction:
            a = QAction(text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.setToolTip(tip or text)
            tb.addAction(a)
            return a

        act(tr("📂 Открыть"), self.choose_repo, "Ctrl+O", tr("Открыть репозиторий (Ctrl+O)"))
        self.toolbar = tb
        tb.addSeparator()
        self.act_refresh = act(tr("⟳ Обновить"), lambda: self.refresh(), "F5", tr("Обновить (F5)"))
        self.act_fetch = act("⇣ Fetch", self.do_fetch, None, tr("Получить данные с удалённого без слияния"))
        self.act_pull = act("⬇ Pull", self.do_pull, None, tr("Fetch + слияние текущей ветки"))
        self.act_push = act("⬆ Push", self.do_push, "Ctrl+Shift+P", tr("Отправить текущую ветку (Ctrl+Shift+P)"))
        tb.addSeparator()
        self.act_branch = act(tr("＋ Ветка"), self.new_branch, "Ctrl+B", tr("Создать ветку от HEAD (Ctrl+B)"))
        tb.addSeparator()
        self.branch_label = QLabel("")
        self.branch_label.setTextFormat(Qt.TextFormat.RichText)
        self.branch_label.setContentsMargins(8, 0, 0, 0)
        tb.addWidget(self.branch_label)

    def _build_menu(self) -> None:
        menu = self.menuBar().addMenu(tr("Настройки"))
        lang_menu = menu.addMenu(tr("Язык"))
        group = QActionGroup(self)
        group.setExclusive(True)
        for code, name in (("ru", "Русский"), ("en", "English")):
            act = lang_menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(i18n.lang() == code)
            group.addAction(act)
            act.triggered.connect(lambda *_, c=code: self.set_language(c))

    def set_language(self, code: str) -> None:
        """Switch the UI language by re-creating the window (keeps repo, tab and commit draft)."""
        if code == i18n.lang():
            return
        draft = ("", False, 0)
        path = None
        if self.git:
            path = self.git.path
            draft = (self.msg_edit.toPlainText(), self.amend.isChecked(), self.tabs.currentIndex())
            self._drafts[path] = draft
        i18n.set_lang(code)
        self.settings.setValue("language", code)
        self.settings.setValue("geometry", self.saveGeometry())
        new = MainWindow(path)
        new._drafts = dict(self._drafts)
        if path:
            new.msg_edit.setPlainText(draft[0])
            new.amend.setChecked(draft[1])
            new.tabs.setCurrentIndex(draft[2])
        QApplication.instance()._gitviz_window = new  # keep a reference
        new.show()
        self.close()

    def _set_repo_actions(self, on: bool) -> None:
        for a in (self.act_refresh, self.act_fetch, self.act_pull, self.act_push, self.act_branch):
            a.setEnabled(on)
        self.tabs.setEnabled(on)
        self.sidebar.setEnabled(on)

    # ============================================================ async infra
    def run_async(self, fn, on_ok, on_err=None) -> None:
        task = Task(fn, on_ok, on_err)
        self._tasks.add(task)
        self._running += 1
        self.progress.show()
        task.signals.done.connect(self._on_task_done)
        self.pool.start(task)

    @Slot(object, object, object)
    def _on_task_done(self, task: Task, result, error) -> None:
        self._tasks.discard(task)
        self._running -= 1
        if self._running <= 0:
            self._running = 0
            self.progress.hide()
        if error is not None:
            (task.on_err or self.show_error)(error)
        elif task.on_ok:
            task.on_ok(result)

    def show_error(self, err) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(tr("Ошибка git"))
        text = str(err)
        box.setText(text if len(text) < 400 else text[:400] + "…")
        if len(text) >= 400:
            box.setDetailedText(text)
        box.exec()

    def _op(self, fn, message: str, full: bool = True, on_ok=None) -> None:
        """Run a mutating git operation in the background, then refresh."""
        if not self.git:
            return
        if self._mutating:
            self.statusBar().showMessage(tr("Дождитесь завершения текущей операции…"), 3000)
            return
        self._mutating = True
        self._update_net_buttons()
        self.statusBar().showMessage(message + "…")

        def ok(res):
            self._mutating = False
            self._update_net_buttons()
            self.statusBar().showMessage(message + tr(" — готово"), 5000)
            if on_ok:
                on_ok(res)
            self.refresh(full=full)

        def err(exc):
            self._mutating = False
            self._update_net_buttons()
            self.statusBar().clearMessage()
            self.show_error(exc)
            self.refresh(full=full)

        self.run_async(fn, ok, err)

    def _update_net_buttons(self) -> None:
        on = self.git is not None and not self._mutating
        for a in (self.act_fetch, self.act_pull, self.act_push, self.act_branch):
            a.setEnabled(on)
        self._update_commit_buttons()

    # ================================================================ repos
    def choose_repo(self) -> None:
        start = self.git.path if self.git else os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(
            self, tr("Выберите репозиторий или папку, в которой лежат репозитории"), start)
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> None:
        """A repository opens directly; a plain folder containing repositories becomes a project group."""
        if not Git.toplevel(path):
            found = self._find_repos(path)
            if found:
                self._import_repos(path, found, open_first=True)
                return
        self.open_repo(path)

    def open_repo(self, path: str, silent: bool = False) -> None:
        top = Git.toplevel(path)
        if not top:
            if silent:
                return
            ans = QMessageBox.question(
                self, tr("Не репозиторий"),
                tr('Папка не является git-репозиторием:\n{0}\n\nИнициализировать здесь новый репозиторий (git init)?', path),
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            try:
                Git(path).run("init")
            except GitError as exc:
                self.show_error(exc)
                return
            top = Git.toplevel(path)
            if not top:
                return
        # remember the UI state of the project we are leaving
        if self.git:
            self._drafts[self.git.path] = (
                self.msg_edit.toPlainText(), self.amend.isChecked(), self.tabs.currentIndex())
        self.git = Git(top)
        self._gen += 1
        self._current_commit = None
        self.settings.setValue("last_repo", top)
        self.add_project(top)
        self._set_repo_actions(True)
        self._update_net_buttons()
        self.commit_info.clear()
        self.commit_files.clear()
        self.commit_diff.clear()
        self.work_diff.clear()
        self.graph.set_commits([], [], 1)
        self.sidebar.clear()
        self.unstaged_list.clear()
        self.staged_list.clear()
        msg, amend, tab = self._drafts.get(top, ("", False, 0))
        self.amend.blockSignals(True)
        self.amend.setChecked(amend)
        self.amend.blockSignals(False)
        self.msg_edit.setPlainText(msg)
        self.tabs.setCurrentIndex(tab)
        self._apply_project_theme(top)
        self._select_head_after_load = True
        self.refresh()

    # ------------------------------------------------------------- projects
    def _projects(self) -> list[str]:
        v = self.settings.value("projects") or []
        return [v] if isinstance(v, str) else list(v)

    def add_project(self, path: str, fill: bool = True) -> None:
        paths = self._projects()
        if not any(os.path.normcase(p) == os.path.normcase(path) for p in paths):
            paths.append(path)
            self.settings.setValue("projects", paths)
        if fill:
            self._fill_projects()

    def _apply_project_theme(self, path: str) -> None:
        """Re-tint the window for the active project: accent stripe, title and tab colors."""
        c = project_color(path)
        self.toolbar.setStyleSheet(f"QToolBar {{ border-bottom: 3px solid {c}; spacing: 4px; padding: 3px; }}")
        self.tabs.setStyleSheet(f"QTabBar::tab:selected {{ border-top: 3px solid {c}; }}")
        self.sidebar.setStyleSheet(f"QTreeWidget {{ border-top: 3px solid {c}; }}")
        self.setWindowTitle(f"GitViz — {os.path.basename(path)}")




    # ------------------------------------------------------- project groups
    def _layout(self) -> dict:
        try:
            d = json.loads(self.settings.value("project_layout") or "{}")
        except (ValueError, TypeError):
            d = {}
        d.setdefault("groups", [])
        d.setdefault("assign", {})
        d.setdefault("collapsed", [])
        return d

    def _save_layout(self, d: dict) -> None:
        self.settings.setValue("project_layout", json.dumps(d, ensure_ascii=False))

    @staticmethod
    def _pkey(path: str) -> str:
        return os.path.normcase(path)

    @staticmethod
    def _is_group(item: QTreeWidgetItem) -> bool:
        return item.data(0, Qt.ItemDataRole.UserRole + 2) is not None

    def _project_items(self) -> list[QTreeWidgetItem]:
        out: list[QTreeWidgetItem] = []
        for i in range(self.projects.topLevelItemCount()):
            top = self.projects.topLevelItem(i)
            if self._is_group(top):
                out.extend(top.child(j) for j in range(top.childCount()))
            else:
                out.append(top)
        return out

    def _fill_projects(self) -> None:
        lay = self._layout()
        groups: list[str] = lay["groups"]
        self._filling = True
        self.projects.clear()
        current = self._pkey(self.git.path) if self.git else ""
        gitems: dict[str, QTreeWidgetItem] = {}
        for g in groups:
            gi = QTreeWidgetItem([f"📁 {g}"])
            gi.setData(0, Qt.ItemDataRole.UserRole + 2, g)
            f = gi.font(0)
            f.setBold(True)
            gi.setFont(0, f)
            gi.setForeground(0, QBrush(QColor("#b0b4ba")))
            self.projects.addTopLevelItem(gi)
            gitems[g] = gi
        cur_item = None
        for p in self._projects():
            name = os.path.basename(p) or p
            item = QTreeWidgetItem([name])
            item.setIcon(0, color_icon(project_color(p)))
            item.setData(0, Qt.ItemDataRole.UserRole, p)
            item.setData(0, Qt.ItemDataRole.UserRole + 1, name)
            item.setToolTip(0, p)
            parent = gitems.get(lay["assign"].get(self._pkey(p), ""))
            if parent is not None:
                parent.addChild(item)
            else:
                self.projects.addTopLevelItem(item)
            if self._pkey(p) == current:
                cur_item = item
        for g, gi in gitems.items():
            gi.setExpanded(g not in lay["collapsed"])
        if cur_item is not None:
            self.projects.setCurrentItem(cur_item)
        self._filling = False
        self._update_group_titles()
        self._refresh_projects()

    def _update_group_titles(self) -> None:
        status = getattr(self, "_proj_status", {})
        for i in range(self.projects.topLevelItemCount()):
            gi = self.projects.topLevelItem(i)
            if not self._is_group(gi):
                continue
            g = gi.data(0, Qt.ItemDataRole.UserRole + 2)
            dirty = 0
            for j in range(gi.childCount()):
                info = status.get(gi.child(j).data(0, Qt.ItemDataRole.UserRole))
                if info:
                    dirty += info[1]
            gi.setText(0, f"📁 {g}  ({gi.childCount()})" + (f"   ● {dirty}" if dirty else ""))

    def _group_toggled(self, item: QTreeWidgetItem) -> None:
        if getattr(self, "_filling", False) or not self._is_group(item):
            return
        lay = self._layout()
        g = item.data(0, Qt.ItemDataRole.UserRole + 2)
        col = set(lay["collapsed"])
        if item.isExpanded():
            col.discard(g)
        else:
            col.add(g)
        lay["collapsed"] = sorted(col)
        self._save_layout(lay)

    def _project_selected(self, item: QTreeWidgetItem) -> None:
        if self._is_group(item):
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if self.git and self._pkey(path) == self._pkey(self.git.path):
            return
        if os.path.isdir(path):
            self.open_repo(path)
        else:
            QMessageBox.warning(self, tr("Папка не найдена"), path)

    def _project_menu(self, pos) -> None:
        item = self.projects.itemAt(pos)
        menu = QMenu(self)
        if item is None:
            menu.addAction(tr("＋ Новая группа…"), self.new_group)
        elif self._is_group(item):
            g = item.data(0, Qt.ItemDataRole.UserRole + 2)
            menu.addAction(tr("Переименовать группу…"), lambda *_: self.rename_group(g))
            menu.addAction(tr("＋ Новая группа…"), self.new_group)
            menu.addAction(tr("Расформировать группу (проекты останутся)"), lambda *_: self.delete_group(g))
        else:
            path = item.data(0, Qt.ItemDataRole.UserRole)
            lay = self._layout()
            cur = lay["assign"].get(self._pkey(path))
            sub = menu.addMenu(tr("Переместить в группу"))
            for g in lay["groups"]:
                act = sub.addAction(g, lambda *_, g=g: self.move_to_group(path, g))
                act.setCheckable(True)
                act.setChecked(g == cur)
            if lay["groups"]:
                sub.addSeparator()
            sub.addAction(tr("＋ Новая группа…"), lambda *_: self.new_group(move_path=path))
            if cur:
                sub.addAction(tr("Без группы"), lambda *_: self.move_to_group(path, None))
            menu.addSeparator()
            menu.addAction(tr("Убрать из списка (файлы не удаляются)"), lambda *_: self.remove_project(path))
        menu.exec(self.projects.viewport().mapToGlobal(pos))

    def new_group(self, checked: bool = False, move_path: str | None = None) -> None:
        name, ok = QInputDialog.getText(self, tr("Новая группа"), tr("Название группы:"))
        name = name.strip()
        if not ok or not name:
            return
        lay = self._layout()
        if name in lay["groups"]:
            QMessageBox.information(self, tr("Группа"), tr('Группа «{0}» уже есть.', name))
        else:
            lay["groups"].append(name)
        if move_path:
            lay["assign"][self._pkey(move_path)] = name
        self._save_layout(lay)
        self._fill_projects()

    def rename_group(self, old: str) -> None:
        new, ok = QInputDialog.getText(self, tr("Переименовать группу"), tr("Новое название:"), text=old)
        new = new.strip()
        if not ok or not new or new == old:
            return
        lay = self._layout()
        if new in lay["groups"]:
            QMessageBox.information(self, tr("Группа"), tr('Группа «{0}» уже есть.', new))
            return
        lay["groups"] = [new if g == old else g for g in lay["groups"]]
        lay["assign"] = {k: (new if v == old else v) for k, v in lay["assign"].items()}
        lay["collapsed"] = [new if g == old else g for g in lay["collapsed"]]
        self._save_layout(lay)
        self._fill_projects()

    def delete_group(self, name: str) -> None:
        lay = self._layout()
        lay["groups"] = [g for g in lay["groups"] if g != name]
        lay["assign"] = {k: v for k, v in lay["assign"].items() if v != name}
        lay["collapsed"] = [g for g in lay["collapsed"] if g != name]
        self._save_layout(lay)
        self._fill_projects()

    def move_to_group(self, path: str, group: str | None) -> None:
        lay = self._layout()
        if group:
            lay["assign"][self._pkey(path)] = group
        else:
            lay["assign"].pop(self._pkey(path), None)
        self._save_layout(lay)
        self._fill_projects()

    def remove_project(self, path: str) -> None:
        self.settings.setValue(
            "projects", [p for p in self._projects() if os.path.normcase(p) != os.path.normcase(path)])
        self._drafts.pop(path, None)
        lay = self._layout()
        lay["assign"].pop(self._pkey(path), None)
        self._save_layout(lay)
        if self.git and os.path.normcase(self.git.path) == os.path.normcase(path):
            rest = self._projects()
            if rest:
                self.open_repo(rest[0])
                return
            self.git = None
            self._gen += 1
            self._set_repo_actions(False)
            self.setWindowTitle("GitViz")
        self._fill_projects()

    def scan_folder(self) -> None:
        root = QFileDialog.getExistingDirectory(self, tr("Папка, в которой искать репозитории"), os.path.expanduser("~"))
        if not root:
            return
        found = self._find_repos(root)
        if not found:
            QMessageBox.information(self, tr("Поиск"), tr("Репозитории не найдены (глубина поиска — 3 уровня)."))
            return
        self._import_repos(root, found, open_first=not self.git)

    @staticmethod
    def _find_repos(root: str) -> list[str]:
        """Repositories inside root (up to 3 levels deep). Does not descend into repositories."""
        skip = {"node_modules", ".venv", "venv", "__pycache__", "$RECYCLE.BIN"}
        found: list[str] = []
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, _files in os.walk(root):
            if ".git" in dirnames or os.path.isfile(os.path.join(dirpath, ".git")):
                found.append(os.path.normpath(dirpath))
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
            if dirpath.rstrip("\\/").count(os.sep) - base_depth >= 3:
                dirnames[:] = []
        return found

    def _import_repos(self, root: str, found: list[str], open_first: bool) -> None:
        """Add repositories as projects; two or more are put into a group named after the folder."""
        for p in found:
            self.add_project(p, fill=False)
        gname = ""
        if len(found) > 1:
            lay = self._layout()
            gname = os.path.basename(root.rstrip("\\/")) or root
            if gname not in lay["groups"]:
                lay["groups"].append(gname)
            for p in found:
                lay["assign"].setdefault(self._pkey(p), gname)
            self._save_layout(lay)
        self._fill_projects()
        self.statusBar().showMessage(
            tr('Добавлено проектов: {0}', len(found)) + (tr(' — в группу «{0}»', gname) if gname else ""), 8000)
        if open_first:
            self.open_repo(found[0])

    def _refresh_projects(self) -> None:
        paths = self._projects()
        if not paths:
            return

        def work() -> dict:
            res = {}
            for p in paths:
                if not os.path.isdir(p):
                    res[p] = None
                    continue
                g = Git(p)
                ahead, behind = g.ahead_behind()
                res[p] = (g.current_branch() or "detached", len(g.status()), ahead, behind)
            return res

        self.run_async(work, self._apply_project_status, lambda _e: None)


    def _apply_project_status(self, res: dict) -> None:
        self._proj_status = res
        for item in self._project_items():
            p = item.data(0, Qt.ItemDataRole.UserRole)
            name = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if p not in res:
                continue
            info = res[p]
            if info is None:
                item.setText(0, tr('{0}\n⚠ папка не найдена', name))
                continue
            branch, dirty, ahead, behind = info
            line = f"⎇ {branch}"
            if dirty:
                line += f"   ● {dirty}"
            if ahead:
                line += f"   ↑{ahead}"
            if behind:
                line += f"   ↓{behind}"
            item.setText(0, f"{name}\n{line}")
        self._update_group_titles()

    def _on_app_state(self, state) -> None:
        if state == Qt.ApplicationState.ApplicationActive and self.git and not self._mutating:
            if time.time() - self._last_refresh > 2:
                self.refresh()

    # =============================================================== refresh
    def refresh(self, full: bool = True) -> None:
        if not self.git:
            return
        git = self.git
        self._gen += 1
        gen = self._gen
        self._last_refresh = time.time()

        def work() -> dict:
            d: dict = {
                "branch": git.current_branch(),
                "upstream": git.upstream(),
                "ab": git.ahead_behind(),
                "status": git.status(),
                "merging": git.is_merging(),
                "head": git.head_hash(),
            }
            if d["merging"]:
                try:
                    rel = git.run("rev-parse", "--git-path", "MERGE_MSG").strip()
                    with open(os.path.join(git.path, rel), encoding="utf-8", errors="replace") as fh:
                        d["merge_msg"] = fh.read().strip()
                except OSError:
                    d["merge_msg"] = ""
            if full:
                commits = git.log(LOG_LIMIT)
                rows, max_lanes = layout(commits)
                d.update(commits=commits, rows=rows, max_lanes=max_lanes, branches=git.branches())
            return d

        self.run_async(work, lambda d: self._apply(d, gen, git), self._refresh_failed)
        if full:
            self._refresh_projects()

    def _refresh_failed(self, exc) -> None:
        self.statusBar().showMessage(tr('Не удалось обновить: {0}', exc), 8000)

    def _apply(self, d: dict, gen: int, git: Git) -> None:
        if gen != self._gen or git is not self.git:
            return
        # branch label
        branch, up = d["branch"], d["upstream"]
        ahead, behind = d["ab"]
        if branch:
            txt = f"⎇ <b>{html.escape(branch)}</b>"
            if up:
                txt += f" &nbsp;→ {html.escape(up)} &nbsp;<span style='color:#81c784'>↑{ahead}</span> "
                txt += f"<span style='color:#ffb74d'>↓{behind}</span>"
            else:
                txt += tr(" &nbsp;<span style='color:#9e9e9e'>(нет upstream — push создаст его)</span>")
        elif d["head"]:
            txt = tr("<span style='color:#ffb74d'>HEAD отсоединён на {0}</span>", d['head'][:8])
        else:
            txt = tr("<span style='color:#9e9e9e'>пустой репозиторий — нет коммитов</span>")
        self.branch_label.setText(txt)
        self.setWindowTitle(f"GitViz — {os.path.basename(git.path)}" + (f" [{branch}]" if branch else ""))

        # graph + sidebar
        if "commits" in d:
            self.graph.set_commits(d["commits"], d["rows"], d["max_lanes"])
            self._fill_sidebar(d["branches"], ahead, behind)
            if self._select_head_after_load:
                self._select_head_after_load = False
                if d["head"]:
                    self.graph.select_hash(d["head"])
            elif self._current_commit:
                self.graph.select_hash(self._current_commit, emit=False)

        # changes
        status: list[FileChange] = d["status"]
        self._fill_files(self.unstaged_list, [c for c in status if c.unstaged], staged=False)
        self._fill_files(self.staged_list, [c for c in status if c.staged], staged=True)
        self.unstaged_title.setText(tr('Изменения (не в индексе): {0}', self.unstaged_list.count()))
        self.staged_title.setText(tr('Готово к коммиту (staged): {0}', self.staged_list.count()))
        self.tabs.setTabText(1, tr('Изменения ({0})', len({c.path for c in status})) if status else tr("Изменения"))
        if self._hint_shown:
            self._hint_shown = False
            self.statusBar().clearMessage()
        self.merge_bar.setVisible(d["merging"])
        if d["merging"] and not self.msg_edit.toPlainText().strip():
            self.msg_edit.setPlainText(d.get("merge_msg", ""))
        self._on_file_selection(self.staged_list.selectedItems() != [] and not self.unstaged_list.selectedItems())
        self._update_commit_buttons()

    # ============================================================== sidebar
    def _fill_sidebar(self, branches, ahead: int, behind: int) -> None:
        self._branches_cache = (branches, ahead, behind)
        favs = self._favorites()
        t = self.sidebar
        t.clear()
        bold = QFont()
        bold.setBold(True)
        fav = QTreeWidgetItem([tr("★ Избранное")])
        local = QTreeWidgetItem([tr("Локальные ветки")])
        remote = QTreeWidgetItem([tr("Удалённые ветки")])
        tags = QTreeWidgetItem([tr("Теги")])
        for g in (fav, local, remote, tags):
            g.setFlags(Qt.ItemFlag.ItemIsEnabled)
            f = g.font(0)
            f.setBold(True)
            g.setFont(0, f)
            g.setForeground(0, QBrush(QColor("#9e9e9e")))
            t.addTopLevelItem(g)
        remotes: dict[str, QTreeWidgetItem] = {}
        for b in sorted(branches, key=lambda x: x.name.lower()):
            if b.kind == "local":
                label = ("● " if b.is_current else "") + b.name
                if b.is_current and (ahead or behind):
                    label += f"   ↑{ahead} ↓{behind}"
                item = QTreeWidgetItem([label])
                if b.is_current:
                    item.setFont(0, bold)
                    item.setForeground(0, QBrush(QColor("#81c784")))
                local.addChild(item)
            elif b.kind == "remote":
                rname, _, short = b.name.partition("/")
                parent = remotes.get(rname)
                if parent is None:
                    parent = QTreeWidgetItem([rname])
                    parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    remote.addChild(parent)
                    remotes[rname] = parent
                item = QTreeWidgetItem([short])
                item.setForeground(0, QBrush(QColor("#4fc3f7")))
                parent.addChild(item)
            else:
                item = QTreeWidgetItem([b.name])
                item.setForeground(0, QBrush(QColor("#ffd54f")))
                tags.addChild(item)
            item.setData(0, Qt.ItemDataRole.UserRole, (b.kind, b.name, b.hash))
            item.setToolTip(0, f"{b.name}\n{b.hash[:10]}" + (f"\nupstream: {b.upstream}" if b.upstream else ""))
            if b.name in favs:
                fi = QTreeWidgetItem([("● " if b.is_current else "") + b.name])
                fi.setForeground(0, item.foreground(0))
                fi.setFont(0, item.font(0))
                fi.setData(0, Qt.ItemDataRole.UserRole, (b.kind, b.name, b.hash))
                fi.setToolTip(0, item.toolTip(0))
                fav.addChild(fi)
                item.setText(0, "★ " + item.text(0))
        if fav.childCount():
            fav.setForeground(0, QBrush(QColor("#ffd54f")))
            fav.setExpanded(True)
        else:
            t.takeTopLevelItem(0)
        local.setExpanded(True)
        remote.setExpanded(True)
        for p in remotes.values():
            p.setExpanded(True)

    def _fav_key(self) -> str:
        return "favorites/" + os.path.normcase(self.git.path).replace("\\", "/").replace(":", "")

    def _favorites(self) -> set[str]:
        if not self.git:
            return set()
        v = self.settings.value(self._fav_key()) or []
        return {v} if isinstance(v, str) else set(v)

    def toggle_favorite(self, name: str) -> None:
        favs = self._favorites()
        favs.symmetric_difference_update({name})
        self.settings.setValue(self._fav_key(), sorted(favs))
        if getattr(self, "_branches_cache", None):
            self._fill_sidebar(*self._branches_cache)

    @staticmethod
    def _item_ref(item: QTreeWidgetItem):
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _sidebar_clicked(self, item: QTreeWidgetItem) -> None:
        ref = self._item_ref(item)
        if ref and self.graph.select_hash(ref[2]):
            self.tabs.setCurrentIndex(0)

    def _sidebar_double_clicked(self, item: QTreeWidgetItem) -> None:
        ref = self._item_ref(item)
        if ref:
            self.checkout_ref(*ref[:2])

    def _sidebar_menu(self, pos) -> None:
        item = self.sidebar.itemAt(pos)
        ref = self._item_ref(item)
        if not ref or not self.git:
            return
        kind, name, h = ref
        menu = QMenu(self)
        is_fav = name in self._favorites()
        menu.addAction(tr("☆ Убрать из избранного") if is_fav else tr("★ Добавить в избранное"),
                       lambda: self.toggle_favorite(name))
        menu.addSeparator()
        menu.addAction(tr("Переключиться (checkout)"), lambda: self.checkout_ref(kind, name))
        if kind != "tag":
            menu.addAction(tr('Влить «{0}» в текущую ветку (merge)', name), lambda: self.merge_ref(name))
        menu.addAction(tr("Создать ветку отсюда…"), lambda: self.new_branch(start=name))
        if kind == "local" and name != self.git.current_branch():
            menu.addSeparator()
            menu.addAction(tr("Удалить ветку"), lambda: self.delete_branch(name))
        menu.exec(self.sidebar.viewport().mapToGlobal(pos))

    # ============================================================== branches
    def checkout_ref(self, kind: str, name: str) -> None:
        git = self.git
        if kind == "remote":
            self._op(lambda: git.checkout_remote(name), f"Checkout {name}")
        else:
            self._op(lambda: git.checkout(name), f"Checkout {name}")

    def new_branch(self, checked: bool = False, start: str = "HEAD") -> None:
        if not self.git:
            return
        name, ok = QInputDialog.getText(self, tr("Новая ветка"), tr('Имя ветки (создаётся от {0}):', start[:12]))
        name = name.strip()
        if not ok or not name:
            return
        git = self.git
        self._op(lambda: git.create_branch(name, start, checkout=True), tr('Ветка {0} создана', name))

    def delete_branch(self, name: str) -> None:
        git = self.git
        if QMessageBox.question(self, tr("Удалить ветку"), tr('Удалить локальную ветку «{0}»?', name)) \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            git.delete_branch(name)
        except GitError as exc:
            if "not fully merged" in str(exc):
                if QMessageBox.warning(
                    self, tr("Ветка не влита"),
                    tr('«{0}» содержит коммиты, которых нет в других ветках.\nУдалить принудительно? Эти коммиты можно потерять.', name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                ) == QMessageBox.StandardButton.Yes:
                    self._op(lambda: git.delete_branch(name, force=True), tr('Ветка {0} удалена', name))
            else:
                self.show_error(exc)
            return
        self.refresh()

    def merge_ref(self, name: str) -> None:
        git = self.git
        self._op(lambda: git.merge(name), f"Merge {name[:20]}")

    def abort_merge(self) -> None:
        git = self.git
        if QMessageBox.question(self, tr("Отменить слияние"), tr("Отменить слияние и вернуть состояние до него?")) \
                == QMessageBox.StandardButton.Yes:
            self.msg_edit.clear()
            self._op(git.merge_abort, tr("Слияние отменено"))

    # ================================================================ remote
    def do_fetch(self) -> None:
        git = self.git
        self._op(git.fetch, "Fetch")

    def do_pull(self) -> None:
        git = self.git
        self._op(git.pull, "Pull")

    def do_push(self) -> None:
        git = self.git
        self._op(git.push, "Push")

    # ================================================================ history
    def _search_next(self) -> None:
        if not self.graph.find_next(self.search.text()):
            self.statusBar().showMessage(tr("Ничего не найдено"), 3000)

    def _on_commit_selected(self, commit) -> None:
        if not self.git:
            return
        self._current_commit = commit.hash
        try:
            info = self.git.commit_info(commit.hash)
            files = self.git.commit_files(commit.hash)
        except GitError as exc:
            self.commit_info.setPlainText(str(exc))
            return
        try:
            date = datetime.fromisoformat(info["date"]).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            date = info["date"]
        refs = "".join(
            f"<span style='background:{c};color:{fg};padding:1px 6px'> {html.escape(r.name)} </span>&nbsp;"
            for r in commit.refs
            for c, fg in [{"head": ("#2e7d32", "#fff"), "local": ("#388e3c", "#fff"),
                           "remote": ("#1565c0", "#fff"), "tag": ("#f9a825", "#202020")}[r.kind]]
        )
        parents = ", ".join(p[:8] for p in info["parents"]) or "—"
        self.commit_info.setHtml(
            tr("<div style='color:#9e9e9e'>Коммит</div><div style='font-family:Consolas,monospace'>{0}</div><p>{1}</p><div><b>{2}</b> &lt;{3}&gt;<br><span style='color:#9e9e9e'>{4}</span><br><span style='color:#9e9e9e'>Родители: {5}</span></div><div style='white-space:pre-wrap;margin-top:8px'>{6}</div>", info['hash'], refs, html.escape(info['author']), html.escape(info['email']), date, parents, html.escape(info['message']))
        )
        self.commit_files.blockSignals(True)
        self.commit_files.clear()
        for st, path in files:
            item = QListWidgetItem(f"{st}  {path}")
            item.setForeground(QBrush(QColor(STATUS_COLORS.get(st, "#cccccc"))))
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.commit_files.addItem(item)
        self.commit_files.blockSignals(False)
        self.commit_diff.clear()
        if files:
            self.commit_files.setCurrentRow(0)
        else:
            self.commit_diff.show_diff(tr("(коммит без изменений файлов)"))

    def _on_commit_file_selected(self, item, _prev=None) -> None:
        if not item or not self.git or not self._current_commit:
            return
        try:
            self.commit_diff.show_diff(self.git.commit_diff(self._current_commit, item.data(Qt.ItemDataRole.UserRole)))
        except GitError as exc:
            self.commit_diff.setPlainText(str(exc))

    def _commit_menu(self, commit, global_pos) -> None:
        if not self.git:
            return
        git = self.git
        menu = QMenu(self)
        for r in commit.refs:
            if r.kind in ("local", "remote"):
                menu.addAction(tr('Переключиться на «{0}»', r.name), lambda kind=r.kind, n=r.name: self.checkout_ref(kind, n))
        if menu.actions():
            menu.addSeparator()
        menu.addAction(tr("Создать ветку здесь…"), lambda: self.new_branch(start=commit.hash))
        menu.addAction(tr("Влить этот коммит в текущую ветку"), lambda: self.merge_ref(commit.hash))
        menu.addAction(tr("Checkout коммита (detached HEAD)"), lambda: self._op(
            lambda: git.checkout(commit.hash), f"Checkout {commit.short}"))
        menu.addSeparator()
        menu.addAction(tr("Копировать хэш"), lambda: QGuiApplication.clipboard().setText(commit.hash))
        menu.exec(global_pos)

    # =============================================================== changes
    def _fill_files(self, lst: QListWidget, changes: list[FileChange], staged: bool) -> None:
        selected = {i.data(Qt.ItemDataRole.UserRole).path for i in lst.selectedItems()}
        lst.blockSignals(True)
        lst.clear()
        for c in changes:
            if c.conflicted:
                letter, color = "!", "#f06292"
            elif staged:
                letter, color = c.index, STATUS_COLORS.get(c.index, "#cccccc")
            else:
                letter = c.worktree
                color = STATUS_COLORS.get(letter, "#cccccc")
            label = f"{letter}  {c.path}"
            if c.orig:
                label = f"{letter}  {c.orig} → {c.path}"
            item = QListWidgetItem(label)
            item.setForeground(QBrush(QColor(color)))
            item.setData(Qt.ItemDataRole.UserRole, c)
            item.setToolTip({"?": tr("Новый (не отслеживается)"), "M": tr("Изменён"), "A": tr("Добавлен"), "D": tr("Удалён"),
                             "R": tr("Переименован"), "!": tr("Конфликт слияния")}.get(letter, letter))
            lst.addItem(item)
            if c.path in selected:
                item.setSelected(True)
        lst.blockSignals(False)

    def _on_file_selection(self, staged: bool) -> None:
        lst, other = (self.staged_list, self.unstaged_list) if staged else (self.unstaged_list, self.staged_list)
        items = lst.selectedItems()
        if not items:
            if not other.selectedItems():
                self.work_diff.clear()
            return
        if other.selectedItems():
            other.blockSignals(True)
            other.clearSelection()
            other.blockSignals(False)
        change: FileChange = items[0].data(Qt.ItemDataRole.UserRole)
        try:
            self.work_diff.show_diff(self.git.diff_worktree(change, staged))
        except GitError as exc:
            self.work_diff.setPlainText(str(exc))

    @staticmethod
    def _paths(lst: QListWidget, selected_only: bool = True) -> list[str]:
        items = lst.selectedItems() if selected_only else [lst.item(i) for i in range(lst.count())]
        return [i.data(Qt.ItemDataRole.UserRole).path for i in items]

    def stage_selected(self) -> None:
        paths = self._paths(self.unstaged_list)
        if paths:
            git = self.git
            self._op(lambda: git.stage(paths), tr("Файлы добавлены в индекс"), full=False)

    def stage_all(self) -> None:
        paths = self._paths(self.unstaged_list, selected_only=False)
        if paths:
            git = self.git
            self._op(lambda: git.stage(paths), tr("Все файлы добавлены в индекс"), full=False)

    def unstage_selected(self) -> None:
        paths = self._paths(self.staged_list)
        if paths:
            git = self.git
            self._op(lambda: git.unstage(paths), tr("Файлы убраны из индекса"), full=False)

    def unstage_all(self) -> None:
        paths = self._paths(self.staged_list, selected_only=False)
        if paths:
            git = self.git
            self._op(lambda: git.unstage(paths), tr("Все файлы убраны из индекса"), full=False)

    def _unstaged_menu(self, pos) -> None:
        items = self.unstaged_list.selectedItems()
        if not items:
            return
        menu = QMenu(self)
        menu.addAction(tr("Добавить в индекс"), self.stage_selected)
        menu.addAction(tr("Отменить изменения…"), self.discard_selected)
        menu.exec(self.unstaged_list.viewport().mapToGlobal(pos))

    def discard_selected(self) -> None:
        changes = [i.data(Qt.ItemDataRole.UserRole) for i in self.unstaged_list.selectedItems()]
        if not changes:
            return
        names = "\n".join(c.path for c in changes[:10]) + ("\n…" if len(changes) > 10 else "")
        ans = QMessageBox.warning(
            self, tr("Отменить изменения"),
            tr('Изменения в этих файлах будут безвозвратно потеряны (новые файлы — удалены):\n\n{0}', names),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ans == QMessageBox.StandardButton.Yes:
            git = self.git
            self._op(lambda: git.discard(changes), tr("Изменения отменены"), full=False)

    # ================================================================ commit
    def _update_commit_buttons(self) -> None:
        has_msg = bool(self.msg_edit.toPlainText().strip())
        has_staged = self.staged_list.count() > 0 or self.amend.isChecked()
        can = self.git is not None and not self._mutating and has_msg and has_staged
        self.btn_commit.setEnabled(can)
        self.btn_commit_push.setEnabled(can)

    def _on_amend_toggled(self, on: bool) -> None:
        if on and self.git and not self.msg_edit.toPlainText().strip() and self.git.has_commits():
            try:
                self.msg_edit.setPlainText(self.git.run("log", "-1", "--format=%B").strip())
            except GitError:
                pass
        self._update_commit_buttons()

    def do_commit(self, push: bool = False) -> None:
        if not self.git or not self.btn_commit.isEnabled():
            return
        git = self.git
        msg = self.msg_edit.toPlainText().strip()
        amend = self.amend.isChecked()

        def work():
            git.commit(msg, amend=amend)
            if push:
                try:
                    git.push()
                except GitError as exc:
                    raise GitError(tr('Коммит создан, но push не удался:\n\n{0}', exc)) from exc

        def done(_res):
            self.msg_edit.clear()
            self.amend.setChecked(False)

        self._op(work, tr("Коммит + push") if push else tr("Коммит"), on_ok=done)

    # ================================================================ events
    def closeEvent(self, event) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        super().closeEvent(event)
